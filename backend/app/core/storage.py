"""Persisted table storage: DuckDB or Postgres/SQL tables + Parquet intermediates.

Large tabular job payloads are no longer written into ``<JOBS_DIR>/<job>.json``.
``persist_job_payload`` extracts every table, writes it to the configured
backend and replaces the table data in the JSON payload with a tiny marker;
``hydrate_job_payload`` transparently loads it back so existing callers see the
same ``job["data"]`` shape. Intermediates (e.g. cleaned pipeline frames) are
stored as Parquet files. ``cleanup_expired_jobs`` removes old jobs and their
storage artifacts according to ``JOBS_RETENTION_DAYS``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from app.core.config import settings

STORAGE_MARKER = "__table_storage__"
_DUCKDB_LOCK = threading.RLock()
_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


class StorageError(RuntimeError):
    """Raised when persisted table storage cannot complete an operation."""


def _safe_name(value: str) -> str:
    cleaned = _SAFE.sub("_", str(value or "")).strip("._")
    return cleaned[:120] or "item"


def _to_frame(raw: Any) -> pd.DataFrame:
    if isinstance(raw, pd.DataFrame):
        return raw
    if isinstance(raw, dict):
        return pd.DataFrame.from_dict(raw)
    if isinstance(raw, list):
        return pd.DataFrame(raw)
    raise StorageError(f"Unsupported table payload type: {type(raw).__name__}")


def _is_marker(value: Any) -> bool:
    return isinstance(value, dict) and STORAGE_MARKER in value


def _marker(key: str, rows: int, columns: list[str], backend: str) -> dict[str, Any]:
    return {
        STORAGE_MARKER: {
            "key": key,
            "rows": int(rows),
            "columns": list(columns),
            "backend": backend,
        }
    }


def _write_parquet(path: Path, frame: pd.DataFrame) -> None:
    """Write a DataFrame as Parquet using DuckDB's native Parquet writer."""
    import duckdb

    path.parent.mkdir(parents=True, exist_ok=True)
    escaped = str(path).replace("'", "''")
    with _DUCKDB_LOCK:
        conn = duckdb.connect()
        try:
            conn.register("_frame", frame)
            conn.execute(f"COPY (SELECT * FROM _frame) TO '{escaped}' (FORMAT PARQUET)")
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# DuckDB backend
# ---------------------------------------------------------------------------

class DuckDBBackend:
    name = "duckdb"

    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.catalog = self.base_dir / "catalog.duckdb"

    def _connect(self):
        import duckdb  # lazy so non-storage code paths do not need it

        return duckdb.connect(str(self.catalog))

    def _ensure_index(self, conn) -> None:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS job_table_index ("
            "job_id VARCHAR, table_key VARCHAR, table_name VARCHAR, rows BIGINT, "
            "columns_json VARCHAR, updated_at VARCHAR, PRIMARY KEY (job_id, table_key))"
        )

    def _table_name(self, job_id: str, key: str) -> str:
        digest = hashlib.sha1(f"{job_id}:{key}".encode("utf-8")).hexdigest()[:20]
        return f"jobdata_{digest}"

    def save_table(self, job_id: str, key: str, frame: pd.DataFrame) -> dict[str, Any]:
        table_name = self._table_name(job_id, key)
        now = datetime.now(timezone.utc).isoformat()
        with _DUCKDB_LOCK:
            conn = self._connect()
            try:
                self._ensure_index(conn)
                try:
                    conn.register("_incoming", frame)
                    conn.execute(
                        f'CREATE OR REPLACE TABLE "{table_name}" AS SELECT * FROM _incoming'
                    )
                    conn.unregister("_incoming")
                except Exception:
                    # Unusual nested dtypes: still persist as Parquet in the
                    # jobs directory and read it back through DuckDB.
                    parquet_dir = self.base_dir / "datasets" / _safe_name(job_id)
                    parquet_dir.mkdir(parents=True, exist_ok=True)
                    path = parquet_dir / f"{_safe_name(key)}.parquet"
                    _write_parquet(path, frame)
                    conn.execute(
                        f"DROP TABLE IF EXISTS \"{table_name}\""
                    )
                    table_name = f"__parquet__:{path.as_posix()}"
                conn.execute(
                    "DELETE FROM job_table_index WHERE job_id = ? AND table_key = ?",
                    [job_id, key],
                )
                conn.execute(
                    "INSERT INTO job_table_index VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        job_id, key, table_name, int(len(frame)),
                        json.dumps([str(c) for c in frame.columns]), now,
                    ],
                )
            finally:
                conn.close()
        return _marker(key, len(frame), [str(c) for c in frame.columns], self.name)

    def load_table(self, job_id: str, key: str) -> Any:
        with _DUCKDB_LOCK:
            conn = self._connect()
            try:
                self._ensure_index(conn)
                row = conn.execute(
                    "SELECT table_name FROM job_table_index WHERE job_id = ? AND table_key = ?",
                    [job_id, key],
                ).fetchone()
                if not row:
                    raise FileNotFoundError(f"Stored table not found: {job_id}/{key}")
                table_name = row[0]
                if str(table_name).startswith("__parquet__:"):
                    path = str(table_name).split(":", 1)[1].replace("'", "''")
                    frame = conn.execute(
                        f"SELECT * FROM read_parquet('{path}')"
                    ).df()
                else:
                    frame = conn.execute(
                        f'SELECT * FROM "{table_name}"'
                    ).df()
            finally:
                conn.close()
        return frame.to_dict(orient="list")

    def delete_job(self, job_id: str) -> int:
        with _DUCKDB_LOCK:
            if not self.catalog.exists():
                return 0
            conn = self._connect()
            try:
                self._ensure_index(conn)
                rows = conn.execute(
                    "SELECT table_name FROM job_table_index WHERE job_id = ?", [job_id]
                ).fetchall()
                for (table_name,) in rows:
                    if str(table_name).startswith("__parquet__:"):
                        path = Path(str(table_name).split(":", 1)[1])
                        try:
                            path.unlink(missing_ok=True)
                        except OSError:
                            pass
                    else:
                        conn.execute(f'DROP TABLE IF EXISTS "{table_name}"')
                conn.execute("DELETE FROM job_table_index WHERE job_id = ?", [job_id])
                return len(rows)
            finally:
                conn.close()

    def stats(self) -> dict[str, Any]:
        with _DUCKDB_LOCK:
            if not self.catalog.exists():
                return {"tables": 0, "jobs": 0, "catalog_bytes": 0}
            conn = self._connect()
            try:
                self._ensure_index(conn)
                tables, jobs = conn.execute(
                    "SELECT COUNT(*), COUNT(DISTINCT job_id) FROM job_table_index"
                ).fetchone()
            finally:
                conn.close()
        return {
            "tables": int(tables or 0),
            "jobs": int(jobs or 0),
            "catalog_bytes": self.catalog.stat().st_size if self.catalog.exists() else 0,
        }


# ---------------------------------------------------------------------------
# Postgres / SQLAlchemy backend (JOBS_STORAGE_BACKEND=postgres)
# ---------------------------------------------------------------------------

class SQLBackend:
    name = "postgres"

    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.url = (
            getattr(settings, "JOBS_STORAGE_SQL_URL", "")
            or getattr(settings, "DATABASE_URL", "")
            or "sqlite:///./jobs_data/storage.db"
        )
        if self.url.startswith("postgresql://"):
            self.url = self.url.replace("postgresql://", "postgresql+psycopg2://", 1)
        self._lock = threading.RLock()
        self._engine = None

    def _get_engine(self):
        if self._engine is None:
            from sqlalchemy import create_engine
            self._engine = create_engine(self.url, pool_pre_ping=True)
        return self._engine

    def _ensure_index(self, conn) -> None:
        from sqlalchemy import text
        conn.execute(text(
            "CREATE TABLE IF NOT EXISTS storage_job_tables ("
            "job_id VARCHAR(128), table_key VARCHAR(255), table_name VARCHAR(128), "
            "rows BIGINT, columns_json TEXT, updated_at VARCHAR(64), "
            "PRIMARY KEY (job_id, table_key))"
        ))

    def _table_name(self, job_id: str, key: str) -> str:
        digest = hashlib.sha1(f"{job_id}:{key}".encode("utf-8")).hexdigest()[:20]
        return f"jobdata_{digest}"

    def save_table(self, job_id: str, key: str, frame: pd.DataFrame) -> dict[str, Any]:
        from sqlalchemy import text
        table_name = self._table_name(job_id, key)
        now = datetime.now(timezone.utc).isoformat()
        engine = self._get_engine()
        with self._lock:
            with engine.begin() as conn:
                self._ensure_index(conn)
                conn.execute(
                    text("DELETE FROM storage_job_tables WHERE job_id = :job AND table_key = :key"),
                    {"job": job_id, "key": key},
                )
            frame.to_sql(table_name, engine, if_exists="replace", index=False)
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO storage_job_tables VALUES "
                        "(:job, :key, :table_name, :rows, :cols, :updated)"
                    ),
                    {
                        "job": job_id, "key": key, "table_name": table_name,
                        "rows": int(len(frame)),
                        "cols": json.dumps([str(c) for c in frame.columns]),
                        "updated": now,
                    },
                )
        return _marker(key, len(frame), [str(c) for c in frame.columns], self.name)

    def load_table(self, job_id: str, key: str) -> Any:
        from sqlalchemy import text
        engine = self._get_engine()
        with self._lock:
            with engine.connect() as conn:
                self._ensure_index(conn)
                row = conn.execute(
                    text("SELECT table_name FROM storage_job_tables WHERE job_id = :job AND table_key = :key"),
                    {"job": job_id, "key": key},
                ).fetchone()
        if not row:
            raise FileNotFoundError(f"Stored table not found: {job_id}/{key}")
        frame = pd.read_sql_table(row[0], engine)
        return frame.to_dict(orient="list")

    def delete_job(self, job_id: str) -> int:
        from sqlalchemy import text
        engine = self._get_engine()
        with self._lock:
            with engine.begin() as conn:
                self._ensure_index(conn)
                rows = conn.execute(
                    text("SELECT table_name FROM storage_job_tables WHERE job_id = :job"),
                    {"job": job_id},
                ).fetchall()
                for (table_name,) in rows:
                    conn.execute(text(f'DROP TABLE IF EXISTS "{table_name}"'))
                conn.execute(
                    text("DELETE FROM storage_job_tables WHERE job_id = :job"), {"job": job_id}
                )
                return len(rows)

    def stats(self) -> dict[str, Any]:
        from sqlalchemy import text
        engine = self._get_engine()
        with self._lock:
            with engine.connect() as conn:
                self._ensure_index(conn)
                tables, jobs = conn.execute(
                    text("SELECT COUNT(*), COUNT(DISTINCT job_id) FROM storage_job_tables")
                ).fetchone()
        return {"tables": int(tables or 0), "jobs": int(jobs or 0), "catalog_bytes": 0}


def _default_base_dir() -> Path:
    try:
        from app.core import job_manager_file as job_manager
        return Path(job_manager.JOBS_DIR)
    except Exception:
        return Path(getattr(settings, "JOBS_DATA_DIR", "./jobs_data"))


def get_backend(base_dir: str | Path | None = None):
    """Return the configured table backend, or None when JSON storage is selected."""
    base = Path(base_dir) if base_dir is not None else _default_base_dir()
    choice = (getattr(settings, "JOBS_STORAGE_BACKEND", "duckdb") or "duckdb").strip().lower()
    if choice in ("json", "off", "none", "disabled"):
        return None
    if choice in ("postgres", "postgresql", "sql", "sqlite"):
        return SQLBackend(base)
    try:
        return DuckDBBackend(base)
    except Exception:
        if choice == "duckdb":
            raise
        return None


# ---------------------------------------------------------------------------
# Job payload persistence / hydration
# ---------------------------------------------------------------------------

def persist_job_payload(job_id: str, payload: dict[str, Any], base_dir: str | Path | None = None) -> dict[str, Any]:
    """Save table data to configured storage and return a lightweight stub payload."""
    backend = get_backend(base_dir)
    if backend is None or not isinstance(payload, dict):
        return payload
    stub: dict[str, Any] = {
        key: value for key, value in payload.items() if key not in ("data", "tables")
    }

    tables = payload.get("tables")
    if isinstance(tables, dict):
        primary_data = payload.get("data")
        if primary_data is not None and not _is_marker(primary_data):
            stub["data"] = backend.save_table(job_id, "primary", _to_frame(primary_data))
        else:
            stub["data"] = primary_data
        table_stubs: dict[str, Any] = {}
        for table_name, meta in tables.items():
            if not isinstance(meta, dict):
                table_stubs[table_name] = meta
                continue
            meta_copy = {key: value for key, value in meta.items() if key != "data"}
            if "data" in meta:
                raw = meta.get("data")
                if raw is not None and not _is_marker(raw):
                    meta_copy["data"] = backend.save_table(
                        job_id, f"table:{table_name}", _to_frame(raw)
                    )
                else:
                    meta_copy["data"] = raw
            table_stubs[table_name] = meta_copy
        stub["tables"] = table_stubs
        return stub

    if "data" in payload:
        raw = payload["data"]
        if raw is not None and not _is_marker(raw):
            stub["data"] = backend.save_table(job_id, "primary", _to_frame(raw))
        else:
            stub["data"] = raw
    return stub


def hydrate_job_payload(job_id: str, job: dict[str, Any] | None, base_dir: str | Path | None = None) -> dict[str, Any] | None:
    """Restore persisted table data stubs back into ``job["data"]``."""
    if not isinstance(job, dict):
        return job
    payload = job.get("data")
    if not isinstance(payload, dict):
        return job
    tables = payload.get("tables")
    has_table_markers = isinstance(tables, dict) and any(
        isinstance(meta, dict) and _is_marker(meta.get("data"))
        for meta in tables.values()
    )
    if not _is_marker(payload.get("data")) and not has_table_markers:
        return job
    backend = get_backend(base_dir)
    if backend is None:
        return job

    def load_marker(marker: dict[str, Any]) -> Any:
        info = marker[STORAGE_MARKER]
        return backend.load_table(job_id, info["key"])

    if _is_marker(payload.get("data")):
        payload["data"] = load_marker(payload["data"])
    if isinstance(tables, dict):
        for meta in tables.values():
            if isinstance(meta, dict) and _is_marker(meta.get("data")):
                meta["data"] = load_marker(meta["data"])
    return job


# ---------------------------------------------------------------------------
# Parquet intermediates + cleanup/stats
# ---------------------------------------------------------------------------

def save_intermediates(
    job_id: str,
    stage: str,
    frames: dict[str, pd.DataFrame],
    base_dir: str | Path | None = None,
) -> list[str]:
    """Write stage frames as Parquet under ``intermediates/<job>/<stage>/``."""
    base = Path(base_dir) if base_dir is not None else _default_base_dir()
    out_dir = base / "intermediates" / _safe_name(job_id) / _safe_name(stage)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []
    for name, frame in frames.items():
        if frame is None:
            continue
        path = out_dir / f"{_safe_name(name)}.parquet"
        _write_parquet(path, frame)
        paths.append(str(path))
    return paths


def storage_stats(base_dir: str | Path | None = None) -> dict[str, Any]:
    """Return storage backend counts and jobs_data footprint."""
    base = Path(base_dir) if base_dir is not None else _default_base_dir()
    backend = get_backend(base)
    job_files = [
        path for path in base.glob("*.json")
        if not path.name.startswith(("analysis_", "pipeline_"))
    ] if base.exists() else []
    intermediate_files = list((base / "intermediates").rglob("*.parquet")) if (base / "intermediates").exists() else []
    report_files = list((base / "reports").rglob("*")) if (base / "reports").exists() else []
    report_bytes = sum(path.stat().st_size for path in report_files if path.is_file())
    backend_stats = backend.stats() if backend is not None else {"tables": 0, "jobs": 0, "catalog_bytes": 0}
    return {
        "backend": backend.name if backend is not None else "json",
        "jobs_count": len(job_files),
        "jobs_json_bytes": sum(path.stat().st_size for path in job_files),
        "intermediate_files": len(intermediate_files),
        "intermediate_bytes": sum(path.stat().st_size for path in intermediate_files),
        "report_bytes": report_bytes,
        "catalog_bytes": backend_stats.get("catalog_bytes", 0),
        "storage_tables": backend_stats.get("tables", 0),
        "storage_jobs": backend_stats.get("jobs", 0),
    }


def cleanup_expired_jobs(
    *,
    base_dir: str | Path | None = None,
    retention_days: int | float | None = None,
    dry_run: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """Delete jobs older than the retention window and their storage artifacts."""
    base = Path(base_dir) if base_dir is not None else _default_base_dir()
    days = float(
        getattr(settings, "JOBS_RETENTION_DAYS", 30)
        if retention_days is None else retention_days
    )
    result: dict[str, Any] = {
        "backend": (get_backend(base).name if get_backend(base) is not None else "json"),
        "retention_days": days,
        "dry_run": bool(dry_run),
        "deleted_jobs": [],
        "deleted_files": 0,
        "deleted_dirs": 0,
        "storage_tables_deleted": 0,
    }
    if days <= 0:
        result["skipped"] = "retention disabled (retention_days <= 0)"
        return result
    if not base.exists():
        return result

    cutoff = (time.time() if now is None else float(now)) - days * 86400
    job_ids: set[str] = set()
    paths_to_delete: list[Path] = []
    for path in base.glob("*.json"):
        if path.name.startswith(("analysis_", "pipeline_")):
            continue
        try:
            if path.stat().st_mtime < cutoff:
                job_ids.add(path.stem)
                paths_to_delete.append(path)
        except OSError:
            continue

    # Analysis records tied to expired jobs are removed with them.
    for path in base.glob("analysis_*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        if data.get("job_id") in job_ids:
            paths_to_delete.append(path)

    directories: list[Path] = []
    for job_id in job_ids:
        pipeline_path = base / f"pipeline_{job_id}.json"
        if pipeline_path.exists():
            paths_to_delete.append(pipeline_path)
        for relative in ("reports", "intermediates", "datasets"):
            directory = base / relative / job_id
            if directory.exists():
                directories.append(directory)
    # Orphan artifact directories whose job metadata is gone and are old.
    for relative in ("reports", "intermediates", "datasets"):
        root = base / relative
        if not root.exists():
            continue
        for directory in root.iterdir():
            if not directory.is_dir():
                continue
            try:
                if directory.name not in job_ids and not (base / f"{directory.name}.json").exists() and directory.stat().st_mtime < cutoff:
                    directories.append(directory)
            except OSError:
                continue

    result["deleted_jobs"] = sorted(job_ids)
    result["deleted_files"] = len(set(paths_to_delete))
    result["deleted_dirs"] = len(set(directories))
    result["paths"] = [str(path) for path in sorted(set(paths_to_delete))][:100]
    if dry_run:
        backend = get_backend(base)
        result["storage_tables_deleted"] = sum(1 for _ in job_ids) if backend is not None else 0
        return result

    backend = get_backend(base)
    for job_id in job_ids:
        if backend is not None:
            try:
                result["storage_tables_deleted"] += backend.delete_job(job_id)
            except Exception:
                pass
    for path in set(paths_to_delete):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    for directory in set(directories):
        import shutil
        shutil.rmtree(directory, ignore_errors=True)
    return result