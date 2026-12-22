import json
import os
import threading
import time
from datetime import date, datetime
from pathlib import Path
from time import perf_counter
from typing import Optional, Dict, Any

from app.core.config import settings
from app.core import storage as table_storage
from app.core.tracing import add_trace_metric, elapsed_ms


JOBS_DIR = Path(getattr(settings, "JOBS_DATA_DIR", "./jobs_data"))
JOBS_DIR.mkdir(exist_ok=True)

# Job/analysis files are written from agent threads while API requests read
# them concurrently (status polling) and OneDrive may briefly lock them.
# Guard read-modify-write cycles with a re-entrant lock and retry atomic
# replaces on Windows sharing violations (WinError 5/32/33).
_JOBS_LOCK = threading.RLock()
_REPLACE_RETRIES = 40
_REPLACE_RETRY_DELAY = 0.05
_WINDOWS_LOCK_ERRORS = {5, 32, 33}


def _get_job_file(job_id: str) -> Path:
    return JOBS_DIR / f"{job_id}.json"


def _record_load(started: float, retries: int = 0) -> None:
    add_trace_metric("job_io_loads", 1)
    add_trace_metric("job_io_load_ms", elapsed_ms(started))
    if retries:
        add_trace_metric("job_io_load_retries", retries)


def _record_save(started: float, payload_bytes: int, retries: int = 0, fallback: bool = False) -> None:
    add_trace_metric("job_io_writes", 1)
    add_trace_metric("job_io_save_ms", elapsed_ms(started))
    add_trace_metric("job_io_write_bytes", payload_bytes)
    add_trace_metric("job_io_max_write_bytes", payload_bytes, op="max")
    if retries:
        add_trace_metric("job_io_replace_retries", retries)
    if fallback:
        add_trace_metric("job_io_direct_writes", 1)


def _load_job(job_id: str, hydrate: bool = True) -> Optional[Dict[str, Any]]:
    """Load job data from JSON file, hydrating persisted tables when requested."""
    file_path = _get_job_file(job_id)
    if not file_path.exists():
        return None

    started = perf_counter()
    retries = 0
    last_error: Optional[Exception] = None
    for _ in range(6):
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            _record_load(started, retries)
            if hydrate:
                data = table_storage.hydrate_job_payload(job_id, data, base_dir=JOBS_DIR)
            return data
        except FileNotFoundError:
            return None
        except json.JSONDecodeError as e:
            # Could be a torn read while the file is being rewritten; retry
            # briefly before declaring the file corrupted.
            last_error = e
            retries += 1
            time.sleep(0.02)
        except PermissionError as e:
            last_error = e
            retries += 1
            time.sleep(0.02)
        except Exception as e:
            print(f"[job_manager_file] Failed to load job '{job_id}': {e}")
            return None

    if isinstance(last_error, json.JSONDecodeError):
        print(f"[job_manager_file] Corrupted JSON for job '{job_id}', resetting file")
    else:
        print(f"[job_manager_file] Failed to load job '{job_id}': {last_error}")
    return None


def _save_job(job_id: str, data: Dict[str, Any]):
    """Save job data to JSON file"""
    file_path = _get_job_file(job_id)

    def _json_default(value):
        if isinstance(value, (datetime, date)):
            return value.isoformat()

        try:
            import numpy as np

            if isinstance(value, np.generic):
                return value.item()
        except Exception:
            pass

        return str(value)

    payload = json.dumps(data, indent=2, default=_json_default)
    started = perf_counter()
    lock_started = perf_counter()

    with _JOBS_LOCK:
        add_trace_metric("job_io_lock_wait_ms", elapsed_ms(lock_started))
        # Unique temp name so concurrent writers can never clobber each other.
        temp_file_path = file_path.with_name(
            f"{file_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        try:
            with open(temp_file_path, 'w', encoding='utf-8') as f:
                f.write(payload)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass

            last_error: Optional[Exception] = None
            for attempt in range(_REPLACE_RETRIES):
                try:
                    os.replace(temp_file_path, file_path)
                    _record_save(started, len(payload.encode("utf-8")), retries=attempt)
                    return
                except OSError as e:
                    winerror = getattr(e, "winerror", None)
                    if isinstance(e, PermissionError) or winerror in _WINDOWS_LOCK_ERRORS:
                        last_error = e
                        # Back off slightly; readers usually finish in ms.
                        time.sleep(_REPLACE_RETRY_DELAY * (1 + min(attempt, 8) // 2))
                    else:
                        raise

            # Last resort after prolonged sharing violation (e.g. OneDrive
            # sync holding the file): overwrite in place.
            print(
                f"[job_manager_file] Atomic replace failed for '{job_id}' "
                f"({last_error}); falling back to direct write"
            )
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write(payload)
            _record_save(started, len(payload.encode("utf-8")), retries=_REPLACE_RETRIES, fallback=True)
        finally:
            try:
                if temp_file_path.exists():
                    temp_file_path.unlink()
            except OSError:
                pass


def create_job(job_id: str, user_id: str | None = None):
    """Create a new job entry (optionally owned by an authenticated user)."""
    data = {
        "status": "pending",
        "progress": 0,
    }
    if user_id:
        data["user_id"] = user_id
    _save_job(job_id, data)


def update_job_status(job_id: str, status: str, progress: int):
    """Update job status and progress"""
    with _JOBS_LOCK:
        data = _load_job(job_id, hydrate=False) or {}
        data.update({
            "status": status,
            "progress": progress,
        })
        _save_job(job_id, data)


def _carry_table_registry(previous: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    """Keep the multi-table registry when a progress save only replaces the primary table."""
    if "tables" in incoming or not isinstance(previous.get("tables"), dict):
        return incoming
    tables = dict(previous["tables"])
    primary = next((name for name, meta in tables.items() if meta.get("primary")), None)
    if primary:
        meta = dict(tables[primary])
        columns = incoming.get("columns")
        if columns is None and isinstance(incoming.get("data"), dict):
            columns = list(incoming["data"].keys())
        if columns is not None:
            meta["columns"] = columns
        if "rows" in incoming:
            meta["rows"] = incoming["rows"]
        elif isinstance(incoming.get("data"), dict):
            meta["rows"] = len(next(iter(incoming["data"].values()), []))
        tables[primary] = meta
    merged = dict(incoming)
    merged["tables"] = tables
    if "relationships" in previous:
        merged["relationships"] = previous["relationships"]
    if "primary_table" in previous:
        merged["primary_table"] = previous["primary_table"]
    return merged


def save_job_data(job_id: str, data: dict, dq: Optional[Dict[str, Any]] = None):
    """Save processed data for a job; tabular data goes to DuckDB/Postgres storage."""
    with _JOBS_LOCK:
        job = _load_job(job_id, hydrate=False) or {}
        previous = job.get("data")
        if isinstance(previous, dict):
            data = _carry_table_registry(previous, data)
        job["data"] = table_storage.persist_job_payload(job_id, data, base_dir=JOBS_DIR)
        if dq is not None:
            job["dq"] = dq
        job["status"] = "completed"
        job["progress"] = 100
        _save_job(job_id, job)


def get_job_data(job_id: str) -> Optional[Dict[str, Any]]:
    """Get job data"""
    job = _load_job(job_id)
    return job.get("data") if job else None


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    """Get the full job record (status, hydrated data, DQ, metrics, trace, ...)."""
    return _load_job(job_id)


def get_job_meta(job_id: str) -> Optional[Dict[str, Any]]:
    """Get job metadata without hydrating persisted tables (fast status/ACL checks)."""
    return _load_job(job_id, hydrate=False)


def save_job_trace(job_id: str, trace_info: Dict[str, Any]):
    """Store the LangSmith flow-root reference on a job."""
    with _JOBS_LOCK:
        job = _load_job(job_id, hydrate=False) or {}
        job["trace"] = trace_info
        _save_job(job_id, job)


def save_job_relationships(job_id: str, relationships: list) -> bool:
    """Persist confirmed table relationships on a job's data payload."""
    with _JOBS_LOCK:
        job = _load_job(job_id, hydrate=False) or {}
        data = job.get("data")
        if not isinstance(data, dict):
            return False
        job["data"] = {**data, "relationships": relationships}
        _save_job(job_id, job)
        return True


def save_job_dq(job_id: str, report: dict) -> bool:
    """Persist a deterministic DQ report on the job record."""
    with _JOBS_LOCK:
        job = _load_job(job_id, hydrate=False) or {}
        job["dq"] = report
        _save_job(job_id, job)
        return True


def save_job_dq_explanation(job_id: str, explanation: dict) -> bool:
    """Persist the LLM explanation of a job's DQ report."""
    with _JOBS_LOCK:
        job = _load_job(job_id, hydrate=False) or {}
        job["dq_explanation"] = explanation
        _save_job(job_id, job)
        return True


def save_job_dq_decisions(job_id: str, decisions: dict) -> bool:
    """Persist analyst accept/reject decisions for DQ findings (separate from report)."""
    with _JOBS_LOCK:
        job = _load_job(job_id, hydrate=False) or {}
        job["dq_decisions"] = decisions
        _save_job(job_id, job)
        return True


def save_job_metrics(job_id: str, report: dict) -> bool:
    """Persist a deterministic metric report on the job record."""
    with _JOBS_LOCK:
        job = _load_job(job_id, hydrate=False) or {}
        job["metrics"] = report
        _save_job(job_id, job)
        return True


def save_job_report(job_id: str, report_meta: dict) -> bool:
    """Persist report artifact metadata produced by the pipeline."""
    with _JOBS_LOCK:
        job = _load_job(job_id, hydrate=False) or {}
        job["report"] = report_meta
        _save_job(job_id, job)
        return True


def save_analysis_trace(analysis_id: str, trace_info: Dict[str, Any]):
    """Store the LangSmith flow-root reference on an analysis."""
    with _JOBS_LOCK:
        analysis = _load_job(f"analysis_{analysis_id}", hydrate=False) or {}
        analysis["trace"] = trace_info
        _save_job(f"analysis_{analysis_id}", analysis)


def create_analysis(
    analysis_id: str,
    job_id: str = None,
    user_id: str = None,
    trace: Optional[Dict[str, Any]] = None,
):
    """Create a new analysis entry"""
    data = {
        "status": "pending",
        "progress": 0,
    }
    if job_id:
        data["job_id"] = job_id
    if user_id:
        data["user_id"] = user_id
    if trace:
        data["trace"] = trace
    with _JOBS_LOCK:
        _save_job(f"analysis_{analysis_id}", data)


def save_analysis(analysis_id: str, eda_result: dict):
    """Save EDA analysis results"""
    with _JOBS_LOCK:
        analysis = _load_job(f"analysis_{analysis_id}", hydrate=False) or {}
        analysis["eda"] = eda_result
        analysis["status"] = "completed"
        analysis["progress"] = 100
        _save_job(f"analysis_{analysis_id}", analysis)


def update_analysis_status(analysis_id: str, status: str, progress: int, message: str = None):
    """Update analysis status"""
    with _JOBS_LOCK:
        analysis = _load_job(f"analysis_{analysis_id}", hydrate=False) or {}
        update = {"status": status, "progress": progress}
        if message is not None:
            update["message"] = message
        analysis.update(update)
        _save_job(f"analysis_{analysis_id}", analysis)


def save_charts(analysis_id: str, charts: list):
    """Save generated charts"""
    with _JOBS_LOCK:
        analysis = _load_job(f"analysis_{analysis_id}", hydrate=False) or {}
        analysis["charts"] = charts
        _save_job(f"analysis_{analysis_id}", analysis)


def save_insights(analysis_id: str, insights: dict):
    """Save AI-generated insights"""
    with _JOBS_LOCK:
        analysis = _load_job(f"analysis_{analysis_id}", hydrate=False) or {}

        if isinstance(insights, dict):
            analysis["insights"] = insights.get("insights", "")
        else:
            analysis["insights"] = insights
        _save_job(f"analysis_{analysis_id}", analysis)


def get_analysis(analysis_id: str) -> Optional[Dict[str, Any]]:
    """Get complete analysis data"""
    return _load_job(f"analysis_{analysis_id}")


def get_status(entity_id: str, entity_type: str = "job") -> Dict[str, Any]:
    """Get status of a job or analysis"""
    prefix = "analysis_" if entity_type == "analysis" else ""
    data = _load_job(f"{prefix}{entity_id}", hydrate=False)

    if not data:
        return {
            "status": "not_found",
            "progress": 0,
            "message": f"{entity_type.capitalize()} not found"
        }

    return {
        "status": data.get("status", "unknown"),
        "progress": data.get("progress", 0),
        "message": data.get("message"),
    }
