"""Self-eval tests for the resumable pipeline DAG and Celery/API wiring.

Run from backend/:
    .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""

import asyncio
import copy
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

import httpx
from fastapi import FastAPI

from app.celery_app import celery_app
from app.core import job_manager_file as jm
from app.core import pipeline as pipeline_core
from app.core.multi_table import build_job_data
from app.core.security import TokenData, get_current_user
from app.routers import pipeline as pipeline_router

try:
    from test_metrics_engine import _synthetic_tables
except ImportError:  # running as tests.test_pipeline
    from tests.test_metrics_engine import _synthetic_tables

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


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


def _payload_from_tables(tables):
    loaded = [(f"{name}.csv", b"", frame) for name, frame in tables.items()]
    return build_job_data(loaded)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="pipeline_jobs_")
        self._orig_jobs_dir = jm.JOBS_DIR
        jm.JOBS_DIR = Path(self._tmp)
        self.tables = _synthetic_tables()
        self.payload = _payload_from_tables(self.tables)

    def tearDown(self):
        jm.JOBS_DIR = self._orig_jobs_dir
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _store_job(self, job_id: str, payload=None):
        jm.create_job(job_id)
        jm.save_job_data(job_id, copy.deepcopy(payload or self.payload))

    def test_explicit_dag_order_and_full_run_outputs(self):
        expected_order = (
            "upload", "profile", "clean", "validate", "compute",
            "charts", "narrative", "forecast", "report",
        )
        self.assertEqual(pipeline_core.STAGE_ORDER, expected_order)
        self.assertEqual(set(pipeline_core.STAGE_RUNNERS), set(expected_order))
        seen = set()
        for stage in expected_order:
            for dependency in pipeline_core.STAGE_DEPENDENCIES[stage]:
                self.assertIn(dependency, seen, f"{stage} depends on later {dependency}")
            seen.add(stage)
        self.assertEqual(
            pipeline_core.STAGE_DEPENDENCIES["report"],
            ("charts", "narrative", "forecast"),
        )

        job_id = "pipe-full"
        self._store_job(job_id)
        state = pipeline_core.run_pipeline(job_id, model_version="test-model")

        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["model_version"], "test-model")
        self.assertEqual(state["rules_version"], "harbor_hearth@1.0.0")
        self.assertEqual(state["order"], list(expected_order))
        self.assertEqual(set(state["stages"]), set(expected_order))
        self.assertEqual(len(state["stages"]["upload"]["cache_key"]), 24)
        self.assertEqual(
            len({entry["cache_key"] for entry in state["stages"].values()}),
            len(expected_order),
        )
        for stage in expected_order:
            entry = state["stages"][stage]
            self.assertEqual(entry["status"], "completed", stage)
            self.assertFalse(entry["cached"], stage)
            self.assertEqual(entry["attempts"], 1, stage)
            self.assertGreaterEqual(entry["duration_ms"], 0, stage)
            self.assertIsNone(entry["error"], stage)
        self.assertTrue((Path(self._tmp) / f"pipeline_{job_id}.json").is_file())

        upload = state["stages"]["upload"]["output"]
        self.assertEqual(upload["table_count"], 7)
        self.assertGreater(upload["rows"], 0)
        profile = state["stages"]["profile"]["output"]
        self.assertEqual(profile["tables"], 7)
        self.assertGreater(profile["issues"], 0)
        clean = state["stages"]["clean"]["output"]
        self.assertEqual(clean["orders_after_cleaning"], 20)
        self.assertEqual(clean["remaining_duplicate_order_ids"], 0)
        validate = state["stages"]["validate"]["output"]
        self.assertTrue(validate["passed"])
        self.assertEqual(validate["summary"], {"total": 5, "passed": 5, "failed": 0})
        compute = state["stages"]["compute"]["output"]
        self.assertEqual(compute["version"], "harbor_hearth@1.0.0")
        self.assertEqual(len(compute["metrics_hash"]), 16)
        self.assertEqual(compute["latest_year"], "2025")

        charts = state["stages"]["charts"]["output"]
        self.assertEqual(charts["count"], 11)
        self.assertEqual(len(set(charts["chart_ids"])), 11)
        narrative = state["stages"]["narrative"]["output"]
        self.assertEqual(narrative["source"], "deterministic")
        self.assertEqual(narrative["sections"], 9)
        self.assertGreater(narrative["chars"], 100)
        forecast = state["stages"]["forecast"]["output"]
        self.assertIn(forecast["selected_method"], ("seasonal_naive", "ets", "linear_trend_seasonality"))
        self.assertIsNotNone(forecast["forecast_usd"])
        self.assertEqual([level["level_pct"] for level in forecast["intervals"]], [80, 95])
        report = state["stages"]["report"]["output"]
        self.assertEqual(report["sections"], [
            "dq", "revenue", "channels", "retention", "products",
            "discounts", "support", "anomalies", "forecast",
        ])
        self.assertEqual(report["charts"], 11)
        self.assertTrue(Path(report["artifacts"]["markdown"]).is_file())
        self.assertTrue(Path(report["artifacts"]["pdf"]).is_file())
        self.assertTrue(Path(report["artifacts"]["json"]).is_file())
        self.assertEqual(len(report["artifacts"]["charts"]), 11)

        job = jm.get_job(job_id)
        self.assertIn("dq", job)
        self.assertIn("metrics", job)
        self.assertEqual(job["report"]["sections"], report["sections"])
        self.assertNotIn("dq", job["data"])
        self.assertNotIn("metrics", job["data"])

    def test_cached_idempotent_run_and_force_recompute(self):
        job_id = "pipe-cache"
        self._store_job(job_id)
        first = pipeline_core.run_pipeline(job_id, model_version="cache-model")
        self.assertEqual(first["status"], "completed")

        with patch.object(
            pipeline_core.metric_engine, "compute_metrics",
            side_effect=AssertionError("compute should be cached"),
        ):
            second = pipeline_core.run_pipeline(job_id, model_version="cache-model")
        self.assertEqual(second["status"], "completed")
        for stage in pipeline_core.STAGE_ORDER:
            entry = second["stages"][stage]
            self.assertTrue(entry["cached"], stage)
            self.assertEqual(entry["status"], "completed", stage)
            self.assertEqual(entry["attempts"], first["stages"][stage]["attempts"], stage)
            self.assertEqual(entry["output"], first["stages"][stage]["output"], stage)
        self.assertEqual(second["data_fingerprint"], first["data_fingerprint"])

        forced = pipeline_core.run_pipeline(job_id, model_version="cache-model", force=True)
        self.assertEqual(forced["status"], "completed")
        for stage in pipeline_core.STAGE_ORDER:
            entry = forced["stages"][stage]
            self.assertFalse(entry["cached"], stage)
            self.assertEqual(entry["attempts"], 2, stage)

    def test_cache_keys_change_with_model_and_data_and_resume_after_failure(self):
        job_id = "pipe-keys"
        self._store_job(job_id)
        first = pipeline_core.run_pipeline(job_id, model_version="model-a")
        self.assertEqual(first["status"], "completed")

        other_model = pipeline_core.run_pipeline(job_id, model_version="model-b")
        self.assertEqual(other_model["status"], "completed")
        self.assertNotEqual(other_model["model_version"], first["model_version"])
        for stage in pipeline_core.STAGE_ORDER:
            self.assertFalse(other_model["stages"][stage]["cached"], stage)
            self.assertNotEqual(
                other_model["stages"][stage]["cache_key"],
                first["stages"][stage]["cache_key"],
                stage,
            )

        changed_tables = _synthetic_tables()
        changed_tables["order_items"].loc[0, "unit_price"] = 101.0
        changed_payload = _payload_from_tables(changed_tables)
        jm.save_job_data(job_id, changed_payload)
        changed_data = pipeline_core.run_pipeline(job_id, model_version="model-b")
        self.assertEqual(changed_data["status"], "completed")
        self.assertNotEqual(changed_data["data_fingerprint"], other_model["data_fingerprint"])
        for stage in pipeline_core.STAGE_ORDER:
            self.assertFalse(changed_data["stages"][stage]["cached"], stage)

        # Interrupted/failed run persists completed stages and resumes without redoing them.
        resume_id = "pipe-resume"
        self._store_job(resume_id)
        original_runner = pipeline_core._STAGE_RUNNERS["forecast"]
        calls = {"count": 0}

        def flaky_forecast(ctx):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("simulated pipeline failure")
            return original_runner(ctx)

        pipeline_core._STAGE_RUNNERS["forecast"] = flaky_forecast
        try:
            failed = pipeline_core.run_pipeline(resume_id, model_version="resume-model")
        finally:
            pipeline_core._STAGE_RUNNERS["forecast"] = original_runner
        self.assertEqual(failed["status"], "failed")
        for stage in ("upload", "profile", "clean", "validate", "compute", "charts", "narrative"):
            self.assertEqual(failed["stages"][stage]["status"], "completed", stage)
        self.assertEqual(failed["stages"]["forecast"]["status"], "failed")
        self.assertIn("simulated pipeline failure", failed["stages"]["forecast"]["error"])
        self.assertEqual(failed["stages"]["forecast"]["attempts"], 1)
        self.assertEqual(failed["stages"]["report"]["status"], "blocked")
        self.assertTrue((Path(self._tmp) / f"pipeline_{resume_id}.json").is_file())

        resumed = pipeline_core.run_pipeline(resume_id, model_version="resume-model")
        self.assertEqual(resumed["status"], "completed")
        for stage in ("upload", "profile", "clean", "validate", "compute", "charts", "narrative"):
            self.assertTrue(resumed["stages"][stage]["cached"], stage)
            self.assertEqual(resumed["stages"][stage]["attempts"], 1, stage)
        self.assertEqual(resumed["stages"]["forecast"]["status"], "completed")
        self.assertFalse(resumed["stages"]["forecast"]["cached"])
        self.assertEqual(resumed["stages"]["forecast"]["attempts"], 2)
        self.assertEqual(resumed["stages"]["report"]["status"], "completed")
        self.assertEqual(resumed["stages"]["report"]["attempts"], 1)


class PipelineApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="pipeline_api_")
        self._orig_jobs_dir = jm.JOBS_DIR
        jm.JOBS_DIR = Path(self._tmp)
        self.app = FastAPI()
        self.app.include_router(pipeline_router.router, prefix="/pipeline")
        self.app.dependency_overrides[get_current_user] = lambda: TokenData(
            user_id="u1", email="u1@x.com", exp=datetime(2030, 1, 1)
        )
        self.client = _SyncAsgiClient(self.app)
        self.job_id = "pipe-api"
        payload = _payload_from_tables(_synthetic_tables())
        jm.create_job(self.job_id)
        jm.save_job_data(self.job_id, payload)

    def tearDown(self):
        self.client.close()
        jm.JOBS_DIR = self._orig_jobs_dir
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_pipeline_endpoints_and_celery_task_wiring(self):
        self.assertEqual(
            celery_app.conf.task_routes["app.core.pipeline.*"], {"queue": "pipeline"}
        )
        self.assertIn("app.core.pipeline.run_job_pipeline", celery_app.tasks)

        not_started = self.client.get(f"/pipeline/jobs/{self.job_id}")
        self.assertEqual(not_started.status_code, 200, not_started.text)
        self.assertEqual(not_started.json()["status"], "not_started")
        self.assertEqual(not_started.json()["order"], list(pipeline_core.STAGE_ORDER))

        response = self.client.post(
            f"/pipeline/jobs/{self.job_id}/run",
            json={"model_version": "api-model"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        state = response.json()
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["model_version"], "api-model")
        self.assertTrue(all(entry["status"] == "completed" for entry in state["stages"].values()))

        fetched = self.client.get(f"/pipeline/jobs/{self.job_id}")
        self.assertEqual(fetched.status_code, 200, fetched.text)
        self.assertEqual(fetched.json()["model_version"], "api-model")
        self.assertEqual(fetched.json()["stages"]["report"]["output"]["sections"][-1], "forecast")

        resumed = self.client.post(
            f"/pipeline/jobs/{self.job_id}/resume",
            json={"model_version": "api-model"},
        )
        self.assertEqual(resumed.status_code, 200, resumed.text)
        self.assertTrue(all(entry["cached"] for entry in resumed.json()["stages"].values()))

        self.assertEqual(self.client.get("/pipeline/jobs/missing").status_code, 404)
        self.assertEqual(
            self.client.post("/pipeline/jobs/missing/run", json={}).status_code, 404
        )
        self.assertEqual(
            self.client.post(
                f"/pipeline/jobs/{self.job_id}/run", json={"ruleset": "missing"}
            ).status_code,
            404,
        )

        # Non-eager Celery path returns queued instead of blocking.
        with (
            patch.object(
                pipeline_router, "celery_app",
                SimpleNamespace(conf=SimpleNamespace(task_always_eager=False)),
            ),
            patch.object(
                pipeline_core.run_pipeline_task, "delay",
                return_value=SimpleNamespace(id="task-123"),
            ),
        ):
            queued = self.client.post(f"/pipeline/jobs/{self.job_id}/run", json={})
        self.assertEqual(queued.status_code, 200, queued.text)
        self.assertEqual(queued.json()["status"], "queued")
        self.assertEqual(queued.json()["task_id"], "task-123")


if __name__ == "__main__":
    unittest.main(verbosity=2)