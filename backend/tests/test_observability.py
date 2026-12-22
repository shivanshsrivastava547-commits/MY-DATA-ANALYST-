"""Self-eval tests for observability summaries/dashboard and stage recording.

Run from backend/:
    .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""

import asyncio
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

from app.core import job_manager_file as jm
from app.core import observability, pipeline as pipeline_core
from app.core.llm_reliability import (
    ReliableLLMClient,
    get_llm_stats,
    reset_llm_reliability_state,
)
from app.core.multi_table import build_job_data
from app.core.security import TokenData, get_current_user
from app.routers import observability as observability_router

try:
    from test_metrics_engine import _synthetic_tables
except ImportError:  # running as tests.test_observability
    from tests.test_metrics_engine import _synthetic_tables


class _SyncAsgiClient:
    def __init__(self, app):
        self._app = app

    def get(self, url: str, **kwargs):
        async def run():
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.get(url, **kwargs)
        return asyncio.run(run())

    def close(self):
        pass


class _FakeMessages:
    def __init__(self, text="hello", error=None):
        self.text = text
        self.error = error
        self.calls = 0

    def create(self, **kwargs):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return SimpleNamespace(
            content=[SimpleNamespace(text=self.text)],
            usage=SimpleNamespace(input_tokens=200, output_tokens=50),
        )


class _FakeClient:
    def __init__(self, text="hello", error=None):
        self.messages = _FakeMessages(text=text, error=error)


def _extra(stage):
    return {"name": f"Test: {stage}", "metadata": {"stage": stage}}


class ObservabilityTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="obs_jobs_")
        self._orig_jobs_dir = jm.JOBS_DIR
        jm.JOBS_DIR = Path(self._tmp)
        observability.reset_observability()
        reset_llm_reliability_state()
        payload = build_job_data([
            (f"{name}.csv", b"", frame) for name, frame in _synthetic_tables().items()
        ])
        self.job_id = "obs-job"
        jm.create_job(self.job_id)
        jm.save_job_data(self.job_id, payload)

    def tearDown(self):
        jm.JOBS_DIR = self._orig_jobs_dir
        observability.reset_observability()
        reset_llm_reliability_state()
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _run_llm_calls(self):
        primary = _FakeClient(text="primary ok")
        client = ReliableLLMClient("gemini", primary, model="gemini-model")
        client.messages.create(
            model="gemini-model", max_tokens=100,
            messages=[{"role": "user", "content": "first"}],
            langsmith_extra=_extra("dq explanation"),
        )
        fallback = _FakeClient(text="Claude rescued this reply")
        failing = ReliableLLMClient(
            "gemini", _FakeClient(error=RuntimeError("503 unavailable")),
            model="gemini-model",
            fallbacks=[("anthropic", "claude-model", fallback)],
        )
        failing.messages.create(
            model="gemini-model", max_tokens=100,
            messages=[{"role": "user", "content": "second"}],
            langsmith_extra=_extra("chat reply"),
        )

    def test_summary_aggregates_pipeline_stages_latency_and_llm_costs(self):
        first = pipeline_core.run_pipeline(self.job_id, model_version="obs-model")
        self.assertEqual(first["status"], "completed")

        summary = observability.get_observability_summary()
        self.assertIn("generated_at", summary)
        self.assertEqual(summary["stage_order"], list(pipeline_core.STAGE_ORDER))
        self.assertEqual(set(summary["stages"]), set(pipeline_core.STAGE_ORDER))
        for stage, stats in summary["stages"].items():
            self.assertEqual(stats["runs"], 1, stage)
            self.assertEqual(stats["completed"], 1, stage)
            self.assertEqual(stats["failed"], 0, stage)
            self.assertEqual(stats["blocked"], 0, stage)
            self.assertEqual(stats["cache_hits"], 0, stage)
            self.assertGreaterEqual(stats["avg_ms"], 0, stage)
            self.assertEqual(stats["error_rate"], 0.0, stage)
        self.assertEqual(summary["totals"]["stage_runs"], 9)
        self.assertEqual(summary["totals"]["stage_errors"], 0)
        self.assertGreater(summary["totals"]["stage_total_ms"], 0)
        self.assertEqual(summary["pipeline_runs"]["total"], 1)
        self.assertEqual(summary["pipeline_runs"]["completed"], 1)
        self.assertEqual(summary["pipeline_runs"]["recent"][0]["job_id"], self.job_id)
        self.assertEqual(summary["pipeline_runs"]["recent"][0]["stages_completed"], 9)
        self.assertEqual(summary["llm"]["requests"], 0)

        cached = pipeline_core.run_pipeline(self.job_id, model_version="obs-model")
        self.assertEqual(cached["status"], "completed")
        cached_summary = observability.get_observability_summary()
        for stage in pipeline_core.STAGE_ORDER:
            stats = cached_summary["stages"][stage]
            self.assertEqual(stats["runs"], 1, stage)
            self.assertEqual(stats["cache_hits"], 1, stage)
        self.assertEqual(cached_summary["pipeline_runs"]["total"], 2)
        self.assertEqual(cached_summary["pipeline_runs"]["recent"][-1]["stages_cached"], 9)

        self._run_llm_calls()
        llm = observability.get_observability_summary()["llm"]
        self.assertEqual(llm["requests"], 2)
        self.assertEqual(llm["provider_calls"], 3)
        self.assertEqual(llm["errors"], 1)
        self.assertEqual(llm["fallbacks"], 1)
        self.assertEqual(llm["total_tokens"], 2 * 250)
        self.assertGreater(llm["cost_usd"], 0)
        self.assertEqual(llm["error_rate"], round(1 / 3, 4))
        self.assertEqual(set(llm["by_stage"]), {"dq explanation", "chat reply"})
        dq = llm["by_stage"]["dq explanation"]
        self.assertEqual((dq["requests"], dq["errors"], dq["provider_calls"]), (1, 0, 1))
        self.assertEqual((dq["input_tokens"], dq["output_tokens"]), (200, 50))
        self.assertGreater(dq["cost_usd"], 0)
        self.assertGreaterEqual(dq["avg_latency_ms"], 0)
        chat = llm["by_stage"]["chat reply"]
        self.assertEqual((chat["requests"], chat["errors"], chat["provider_calls"]), (1, 1, 2))
        self.assertEqual(chat["fallbacks"], 1)
        self.assertEqual((chat["input_tokens"], chat["output_tokens"]), (200, 50))
        self.assertEqual(chat["error_rate"], 0.5)
        totals = observability.get_observability_summary()["totals"]
        self.assertEqual(totals["llm_errors"], 1)
        self.assertEqual(totals["llm_total_tokens"], 500)
        self.assertGreater(totals["llm_cost_usd"], 0)

    def test_failed_stage_recorded_with_error_rate(self):
        original = pipeline_core._STAGE_RUNNERS["forecast"]

        def broken(ctx):
            raise RuntimeError("forecast exploded")

        pipeline_core._STAGE_RUNNERS["forecast"] = broken
        try:
            state = pipeline_core.run_pipeline(self.job_id, model_version="fail-model")
        finally:
            pipeline_core._STAGE_RUNNERS["forecast"] = original
        self.assertEqual(state["status"], "failed")
        summary = observability.get_observability_summary()
        forecast = summary["stages"]["forecast"]
        self.assertEqual((forecast["runs"], forecast["failed"]), (1, 1))
        self.assertEqual(forecast["error_rate"], 1.0)
        self.assertEqual(forecast["last_status"], "failed")
        self.assertEqual(summary["stages"]["report"]["blocked"], 1)
        self.assertEqual(summary["totals"]["stage_errors"], 1)
        self.assertGreater(summary["totals"]["stage_error_rate"], 0)
        self.assertEqual(summary["pipeline_runs"]["failed"], 1)
        events = [event for event in summary["recent_events"] if event["stage"] == "forecast"]
        self.assertEqual(len(events), 1)
        self.assertIn("forecast exploded", events[0]["error"])

    def test_summary_endpoint_and_dashboard_html(self):
        self._run_llm_calls()
        pipeline_core.run_pipeline(self.job_id, model_version="dash-model")
        app = FastAPI()
        app.include_router(observability_router.router, prefix="/observability")
        app.dependency_overrides[get_current_user] = lambda: TokenData(
            user_id="u1", email="u1@x.com", exp=datetime(2030, 1, 1)
        )
        client = _SyncAsgiClient(app)
        try:
            summary_response = client.get("/observability/summary")
            self.assertEqual(summary_response.status_code, 200, summary_response.text)
            body = summary_response.json()
            for key in ("generated_at", "stages", "stage_order", "pipeline_runs", "llm", "totals"):
                self.assertIn(key, body)
            self.assertIn("upload", body["stages"])
            self.assertIn("report", body["stages"])
            self.assertEqual(body["llm"]["requests"], 2)
            self.assertGreater(body["totals"]["llm_cost_usd"], 0)

            dashboard = client.get("/observability/dashboard")
            self.assertEqual(dashboard.status_code, 200, dashboard.text)
            self.assertTrue(dashboard.headers["content-type"].startswith("text/html"))
            page = dashboard.text
            for text in (
                "Pipeline Observability",
                "Pipeline stages",
                "LLM by stage",
                "Recent pipeline runs",
                "upload",
                "report",
                "forecast",
                "dq explanation",
                "chat reply",
                "obs-job",
                "stage error rate",
                "estimated LLM cost",
            ):
                self.assertIn(text, page)
            self.assertNotIn("None", page)
        finally:
            client.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)