"""Self-eval tests for DuckDB/Postgres storage, Parquet intermediates and cleanup.

Run from backend/:
    .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

import duckdb
import httpx
from fastapi import FastAPI

from app.core import job_manager_file as jm
from app.core import storage
from app.core.config import settings
from app.core.multi_table import build_job_data
from app.core.security import TokenData, get_current_user
from app.routers import storage as storage_router

try:
    from test_metrics_engine import _synthetic_tables
except ImportError:  # running as tests.test_storage
    from tests.test_metrics_engine import _synthetic_tables

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "benchmark_harbor_hearth" / "data"


class _SyncAsgiClient:
    def __init__(self, app):
        self._app = app

    def request(self, method: str, url: str, **kwargs):
        async def run():
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.request(method, url, **kwargs)
        return asyncio.run(run())

    def get(self, url: str, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs):
        return self.request("POST", url, **kwargs)

    def close(self):
        pass


def _payload(tables=None):
    tables = tables or _synthetic_tables()
    loaded = [(f"{name}.csv", b"", frame) for name, frame in tables.items()]
    return build_job_data(loaded)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="storage_jobs_")
        self._orig_jobs_dir = jm.JOBS_DIR
        jm.JOBS_DIR = Path(self._tmp)
        self.payload = _payload()

    def tearDown(self):
        jm.JOBS_DIR = self._orig_jobs_dir
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _store(self, job_id, payload=None, backend="duckdb", sql_url=""):
        with (
            patch.object(settings, "JOBS_STORAGE_BACKEND", backend),
            patch.object(settings, "JOBS_STORAGE_SQL_URL", sql_url),
        ):
            jm.create_job(job_id)
            jm.save_job_data(job_id, payload or self.payload)

    def test_duckdb_roundtrip_shrinks_json_and_preserves_shape(self):
        job_id = "duck-job"
        with patch.object(settings, "JOBS_STORAGE_BACKEND", "duckdb"):
            jm.create_job(job_id)
            jm.save_job_data(job_id, self.payload)
            raw = json.loads((Path(self._tmp) / f"{job_id}.json").read_text(encoding="utf-8"))
            self.assertEqual(raw["data"]["data"].keys(), {"__table_storage__"})
            self.assertEqual(
                raw["data"]["tables"]["orders"]["data"].keys(), {"__table_storage__"}
            )
            self.assertEqual(
                raw["data"]["tables"]["customers"]["data"]["__table_storage__"]["rows"], 9
            )
            raw_size = (Path(self._tmp) / f"{job_id}.json").stat().st_size
            self.assertLess(raw_size, 20_000)
            self.assertLess(raw_size, len(json.dumps(self.payload)))
            self.assertTrue((Path(self._tmp) / "catalog.duckdb").is_file())

            hydrated = jm.get_job(job_id)
            self.assertEqual(
                json.dumps(hydrated["data"], sort_keys=True),
                json.dumps(self.payload, sort_keys=True),
            )
            self.assertEqual(hydrated["status"], "completed")
            self.assertEqual(len(jm.get_job_data(job_id)["tables"]), 7)

            # Status/metadata writes must not re-embed table data in JSON.
            jm.update_job_status(job_id, "processing", 40)
            raw_after = json.loads((Path(self._tmp) / f"{job_id}.json").read_text(encoding="utf-8"))
            self.assertEqual(raw_after["data"]["data"].keys(), {"__table_storage__"})
            self.assertEqual((Path(self._tmp) / f"{job_id}.json").stat().st_size, raw_size)
            self.assertEqual(jm.get_status(job_id)["status"], "processing")

            relationships = [{
                "from_table": "orders", "from_column": "customer_id",
                "to_table": "customers", "to_column": "customer_id",
                "confidence": 1.0, "reason": "confirmed", "confirmed": True,
            }]
            self.assertTrue(jm.save_job_relationships(job_id, relationships))
            raw_rel = json.loads((Path(self._tmp) / f"{job_id}.json").read_text(encoding="utf-8"))
            self.assertEqual(raw_rel["data"]["relationships"], relationships)
            self.assertIn("__table_storage__", raw_rel["data"]["data"])
            hydrated_rel = jm.get_job(job_id)
            self.assertEqual(hydrated_rel["data"]["relationships"], relationships)
            self.assertEqual(len(hydrated_rel["data"]["data"]["order_id"]), 27)

            stats = storage.storage_stats(self._tmp)
            self.assertEqual(stats["backend"], "duckdb")
            self.assertEqual(stats["jobs_count"], 1)
            self.assertEqual(stats["storage_tables"], 7)
            self.assertGreater(stats["catalog_bytes"], 0)

    def test_legacy_single_table_roundtrip_and_json_backend_fallback(self):
        legacy = {
            "filename": "orders.csv",
            "columns": ["order_id", "amount"],
            "rows": 3,
            "data": {"order_id": ["O1", "O2", "O3"], "amount": [10, 20, 30]},
        }
        job_id = "legacy-storage"
        self._store(job_id, payload=legacy)
        raw = json.loads((Path(self._tmp) / f"{job_id}.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["data"]["data"].keys(), {"__table_storage__"})
        self.assertEqual(jm.get_job_data(job_id), legacy)

        json_job = "json-job"
        payload = _payload({"orders": _synthetic_tables()["orders"]})
        with patch.object(settings, "JOBS_STORAGE_BACKEND", "json"):
            jm.create_job(json_job)
            jm.save_job_data(json_job, payload)
        raw_json = json.loads((Path(self._tmp) / f"{json_job}.json").read_text(encoding="utf-8"))
        self.assertNotIn("__table_storage__", raw_json["data"]["data"])
        self.assertEqual(raw_json["data"]["data"], payload["data"])
        with patch.object(settings, "JOBS_STORAGE_BACKEND", "json"):
            self.assertEqual(jm.get_job_data(json_job), payload)
            self.assertEqual(storage.storage_stats(self._tmp)["backend"], "json")

    def test_parquet_intermediates_written_and_readable(self):
        frames = {
            "orders": _synthetic_tables()["orders"],
            "items": _synthetic_tables()["order_items"],
        }
        paths = storage.save_intermediates("inter-job", "clean", frames, base_dir=self._tmp)
        self.assertEqual(len(paths), 2)
        for path in paths:
            self.assertTrue(Path(path).is_file())
            self.assertTrue(str(path).endswith(".parquet"))
            self.assertTrue(str(path).startswith(str(Path(self._tmp) / "intermediates" / "inter-job" / "clean")))
        conn = duckdb.connect()
        try:
            rows = conn.execute(
                f"SELECT COUNT(*) FROM read_parquet('{paths[0].replace(chr(92), '/')}')"
            ).fetchone()[0]
            cols = conn.execute(
                f"DESCRIBE SELECT * FROM read_parquet('{paths[1].replace(chr(92), '/')}')"
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual(rows, len(frames["orders"]))
        self.assertEqual([row[0] for row in cols], list(frames["items"].columns))
        stats = storage.storage_stats(self._tmp)
        self.assertEqual(stats["intermediate_files"], 2)
        self.assertGreater(stats["intermediate_bytes"], 0)

    def test_sql_postgres_backend_roundtrip_and_cleanup(self):
        job_id = "sql-job"
        sql_url = f"sqlite:///{(Path(self._tmp) / 'storage.sqlite').as_posix()}"
        with (
            patch.object(settings, "JOBS_STORAGE_BACKEND", "postgres"),
            patch.object(settings, "JOBS_STORAGE_SQL_URL", sql_url),
        ):
            jm.create_job(job_id)
            jm.save_job_data(job_id, self.payload)
            raw = json.loads((Path(self._tmp) / f"{job_id}.json").read_text(encoding="utf-8"))
            self.assertIn("__table_storage__", raw["data"]["data"])
            self.assertEqual(raw["data"]["data"]["__table_storage__"]["backend"], "postgres")
            self.assertFalse((Path(self._tmp) / "catalog.duckdb").exists())
            hydrated = jm.get_job(job_id)
            self.assertEqual(
                json.dumps(hydrated["data"], sort_keys=True),
                json.dumps(self.payload, sort_keys=True),
            )
            stats = storage.storage_stats(self._tmp)
            self.assertEqual(stats["backend"], "postgres")
            self.assertEqual(stats["storage_tables"], 7)
            self.assertEqual(stats["storage_jobs"], 1)

            old = time.time() - 40 * 86400
            os.utime(Path(self._tmp) / f"{job_id}.json", (old, old))
            result = storage.cleanup_expired_jobs(base_dir=self._tmp, retention_days=30)
            self.assertEqual(result["deleted_jobs"], [job_id])
            self.assertEqual(result["storage_tables_deleted"], 7)
            self.assertEqual(storage.storage_stats(self._tmp)["storage_tables"], 0)

    def test_retention_cleanup_dry_run_and_disabled(self):
        with patch.object(settings, "JOBS_STORAGE_BACKEND", "duckdb"):
            old_id, fresh_id = "old-job", "fresh-job"
            for job_id in (old_id, fresh_id):
                jm.create_job(job_id)
                jm.save_job_data(job_id, self.payload)
            jm.create_analysis("old-analysis", old_id, user_id="auth_u1")
            pipeline_file = Path(self._tmp) / f"pipeline_{old_id}.json"
            pipeline_file.write_text("{}", encoding="utf-8")
            report_dir = Path(self._tmp) / "reports" / old_id
            report_dir.mkdir(parents=True, exist_ok=True)
            (report_dir / "report.md").write_text("old report", encoding="utf-8")
            paths = storage.save_intermediates(
                old_id, "clean", {"orders": _synthetic_tables()["orders"]}, base_dir=self._tmp
            )
            old_ts = time.time() - 40 * 86400
            for target in (
                Path(self._tmp) / f"{old_id}.json",
                Path(self._tmp) / "analysis_old-analysis.json",
                pipeline_file,
            ):
                os.utime(target, (old_ts, old_ts))

            dry = storage.cleanup_expired_jobs(
                base_dir=self._tmp, retention_days=30, dry_run=True
            )
            self.assertEqual(dry["deleted_jobs"], [old_id])
            self.assertTrue((Path(self._tmp) / f"{old_id}.json").exists())
            self.assertTrue(Path(paths[0]).exists())
            self.assertEqual(storage.storage_stats(self._tmp)["storage_tables"], 14)

            disabled = storage.cleanup_expired_jobs(
                base_dir=self._tmp, retention_days=0
            )
            self.assertEqual(disabled["deleted_jobs"], [])
            self.assertIn("skipped", disabled)

            real = storage.cleanup_expired_jobs(base_dir=self._tmp, retention_days=30)
            self.assertEqual(real["deleted_jobs"], [old_id])
            self.assertNotIn(old_id, [p.stem for p in Path(self._tmp).glob("*.json")])
            self.assertFalse((Path(self._tmp) / f"{old_id}.json").exists())
            self.assertFalse((Path(self._tmp) / "analysis_old-analysis.json").exists())
            self.assertFalse(pipeline_file.exists())
            self.assertFalse(report_dir.exists())
            self.assertFalse(Path(paths[0]).exists())
            self.assertTrue((Path(self._tmp) / f"{fresh_id}.json").exists())
            self.assertTrue((Path(self._tmp) / "catalog.duckdb").exists())
            stats = storage.storage_stats(self._tmp)
            self.assertEqual(stats["jobs_count"], 1)
            self.assertEqual(stats["storage_tables"], 7)
            self.assertEqual(stats["storage_jobs"], 1)

    def test_storage_api_stats_and_cleanup(self):
        with patch.object(settings, "JOBS_STORAGE_BACKEND", "duckdb"):
            jm.create_job("api-job")
            jm.save_job_data("api-job", self.payload)
            old = time.time() - 40 * 86400
            os.utime(Path(self._tmp) / "api-job.json", (old, old))
            app = FastAPI()
            app.include_router(storage_router.router, prefix="/storage")
            app.dependency_overrides[get_current_user] = lambda: TokenData(
                user_id="u1", email="u1@x.com", exp=datetime(2030, 1, 1)
            )
            client = _SyncAsgiClient(app)
            try:
                stats = client.get("/storage/stats")
                self.assertEqual(stats.status_code, 200, stats.text)
                self.assertEqual(stats.json()["backend"], "duckdb")
                self.assertEqual(stats.json()["storage_tables"], 7)

                dry = client.post("/storage/cleanup", json={"retention_days": 30, "dry_run": True})
                self.assertEqual(dry.status_code, 200, dry.text)
                self.assertEqual(dry.json()["deleted_jobs"], ["api-job"])
                self.assertTrue((Path(self._tmp) / "api-job.json").exists())

                cleaned = client.post("/storage/cleanup", json={"retention_days": 30})
                self.assertEqual(cleaned.status_code, 200, cleaned.text)
                self.assertEqual(cleaned.json()["deleted_jobs"], ["api-job"])
                self.assertFalse((Path(self._tmp) / "api-job.json").exists())
                self.assertEqual(client.get("/storage/stats").json()["storage_tables"], 0)
            finally:
                client.close()


@unittest.skipUnless(DATA_DIR.is_dir(), "benchmark dataset not present")
class BenchmarkStorageTests(unittest.TestCase):
    def test_benchmark_tables_persist_small_json_and_roundtrip(self):
        from app.agents.file_processor import read_table

        tmp = tempfile.mkdtemp(prefix="storage_bench_")
        orig = jm.JOBS_DIR
        jm.JOBS_DIR = Path(tmp)
        try:
            loaded = []
            for path in sorted(DATA_DIR.glob("*.csv")):
                content = path.read_bytes()
                loaded.append((path.name, content, read_table(content, path.name)))
            payload = build_job_data(loaded)
            with patch.object(settings, "JOBS_STORAGE_BACKEND", "duckdb"):
                jm.create_job("bench-storage")
                started = time.perf_counter()
                jm.save_job_data("bench-storage", payload)
                save_ms = round((time.perf_counter() - started) * 1000, 1)
                raw_path = Path(tmp) / "bench-storage.json"
                raw_size = raw_path.stat().st_size
                original_size = len(json.dumps(payload))
                self.assertLess(raw_size, original_size / 10)
                self.assertIn("__table_storage__", raw_path.read_text(encoding="utf-8"))
                started = time.perf_counter()
                hydrated = jm.get_job("bench-storage")
                load_ms = round((time.perf_counter() - started) * 1000, 1)
                self.assertEqual(
                    sorted(hydrated["data"]["tables"]), sorted(payload["tables"])
                )
                self.assertEqual(
                    len(hydrated["data"]["data"]["order_id"]),
                    len(payload["data"]["order_id"]),
                )
                self.assertEqual(
                    list(hydrated["data"]["columns"]), list(payload["columns"])
                )
                self.assertEqual(
                    len(hydrated["data"]["tables"]["customers"]["data"]["customer_id"]),
                    len(payload["tables"]["customers"]["data"]["customer_id"]),
                )
                stats = storage.storage_stats(tmp)
                self.assertEqual(stats["storage_tables"], 7)
                self.assertEqual(stats["storage_jobs"], 1)
                print(
                    f"\n[benchmark storage] json {original_size} -> {raw_size} bytes, "
                    f"save {save_ms}ms, hydrate {load_ms}ms, catalog {stats['catalog_bytes']} bytes"
                )
        finally:
            jm.JOBS_DIR = orig
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)