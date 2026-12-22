"""Self-eval tests for anomaly detection and the reusable bulk-order rule.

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

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

import httpx
import pandas as pd
from fastapi import FastAPI

from app.core import job_manager_file as jm
from app.core.anomaly import (
    analyze_anomalies,
    apply_bulk_order_rule,
    detect_series,
    iqr_detect,
    is_bulk_order,
    robust_z_detect,
    stl_residual_detect,
)
from app.core.metric_engine import compute_metrics, unwrap_metrics
from app.core.multi_table import build_job_data
from app.core.report_builder import build_report, render_markdown
from app.core.security import TokenData, get_current_user
from app.routers import anomalies as anomalies_router

try:
    from test_metrics_engine import _synthetic_tables
except ImportError:  # running as tests.test_anomaly
    from tests.test_metrics_engine import _synthetic_tables

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.pipeline import run_benchmark_pipeline

BENCHMARK_DIR = ROOT / "benchmark_harbor_hearth"
DATA_DIR = BENCHMARK_DIR / "data"
GROUND_TRUTH = BENCHMARK_DIR / "ground_truth.json"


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


def _numeric_leaves(node, path=""):
    if isinstance(node, dict):
        if set(node.keys()) == {"value", "rule", "query", "version"}:
            yield path, node
            return
        for key, value in node.items():
            yield from _numeric_leaves(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _numeric_leaves(value, f"{path}[{index}]")
    elif isinstance(node, (int, float)) and not isinstance(node, bool):
        yield path, node


class AnomalyDetectorTests(unittest.TestCase):
    def test_robust_z_iqr_and_stl_residual_detect_injected_outlier(self):
        months = [f"{year}-{month:02d}" for year in (2024, 2025) for month in range(1, 13)]
        values = [1000.0 + (index % 12) * 10.0 for index in range(24)]
        values[17] = 50000.0  # 2025-06
        flags = detect_series(months, values)
        spike = next(item for item in flags if item["label"] == "2025-06")
        self.assertEqual(spike["direction"], "spike")
        self.assertAlmostEqual(spike["value"], 50000.0)
        self.assertEqual(set(spike["methods"]), {"robust_z", "iqr", "stl_residual"})
        self.assertGreater(spike["robust_z"], 3.5)
        self.assertGreater(spike["stl_residual_z"], 3.5)
        self.assertIn("2025-06", [item["label"] for item in flags])

        robust = robust_z_detect(values)
        self.assertTrue(robust["flags"][17])
        iqr = iqr_detect(values)
        self.assertTrue(iqr["flags"][17])
        stl = stl_residual_detect(values, labels=months)
        self.assertTrue(stl["flags"][17])

    def test_analyze_anomalies_covers_spend_revenue_and_orders(self):
        spend = [
            {"channel": "A", "month": month, "spend_usd": 1000.0}
            for month in [f"2024-{m:02d}" for m in range(1, 13)] + [f"2025-{m:02d}" for m in range(1, 13)]
        ]
        spend[-7] = {"channel": "A", "month": "2025-06", "spend_usd": 50000.0}
        revenue = [
            {"month": row["month"], "revenue_usd": 1000.0}
            for row in spend
        ]
        revenue[-7] = {"month": "2025-06", "revenue_usd": 9000.0}
        orders = [{"month": row["month"], "orders": 100} for row in spend]
        orders[-7] = {"month": "2025-06", "orders": 900}

        report = analyze_anomalies(spend, revenue, orders)
        self.assertEqual(report["detectors"], ["robust_z", "iqr", "stl_residual"])
        self.assertEqual(report["summary"]["channels_checked"], 1)
        self.assertEqual(report["summary"]["months_checked"], 24)
        self.assertGreaterEqual(report["summary"]["spend_anomalies"], 1)
        self.assertEqual(report["spend_anomalies"][0]["channel"], "A")
        self.assertEqual(report["spend_anomalies"][0]["month"], "2025-06")
        self.assertIn("2025-06", [item["label"] for item in report["revenue_outliers"]])
        self.assertIn("2025-06", [item["label"] for item in report["order_outliers"]])
        self.assertGreaterEqual(report["summary"]["detector_counts"]["robust_z"], 1)
        self.assertGreaterEqual(report["summary"]["detector_counts"]["iqr"], 1)
        self.assertGreaterEqual(report["summary"]["detector_counts"]["stl_residual"], 1)

        self.assertEqual(analyze_anomalies([], [], [])["summary"]["spend_anomalies"], 0)

    def test_bulk_order_rule_is_reusable(self):
        order_ids = pd.Series(["O1", "O2", "O3"])
        item_order_ids = pd.Series(["O1", "O1", "O2"])
        quantities = pd.Series([10, 10, 5])
        total_qty, is_bulk = apply_bulk_order_rule(order_ids, item_order_ids, quantities, threshold=20)
        self.assertEqual(total_qty.tolist(), [20.0, 5.0, 0.0])
        self.assertEqual(is_bulk.tolist(), [True, False, False])
        self.assertTrue(is_bulk_order(20, 20))
        self.assertFalse(is_bulk_order(19.9, 20))
        self.assertFalse(is_bulk_order(None, 20))


class AnomalyEngineTests(unittest.TestCase):
    def test_metric_engine_traces_detector_report_and_keeps_bulk_values(self):
        tables = _synthetic_tables()
        report = compute_metrics(tables)
        values = report["values"]
        anomalies = values["anomalies"]
        detector_report = anomalies["detector_report"]
        self.assertEqual(detector_report["detectors"], ["robust_z", "iqr", "stl_residual"])
        self.assertIn("summary", detector_report)
        self.assertEqual(
            set(detector_report["summary"]["detector_counts"]),
            {"robust_z", "iqr", "stl_residual"},
        )
        self.assertEqual(anomalies["bulk_orders_completed"], 1)
        self.assertEqual(anomalies["bulk_revenue_usd"], 205.0)
        self.assertEqual(unwrap_metrics(report["metrics"]), values)

        trace_root = report["metrics"]["anomalies"]["detector_report"]
        leaves = list(_numeric_leaves(trace_root))
        self.assertGreater(len(leaves), 10)
        self.assertEqual([path for path, node in leaves if not isinstance(node, dict)], [])
        for _, node in leaves:
            self.assertEqual(set(node), {"value", "rule", "query", "version"})
            self.assertEqual(node["rule"], "anomalies.detectors")
            self.assertEqual(node["version"], "harbor_hearth@1.0.0")
            self.assertIn("anomaly detectors", node["query"])
        leaf = trace_root["summary"]["spend_anomalies"]
        self.assertAlmostEqual(leaf["value"], detector_report["summary"]["spend_anomalies"])


class AnomalyApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="anomaly_jobs_")
        self._orig_jobs_dir = jm.JOBS_DIR
        jm.JOBS_DIR = Path(self._tmp)
        self.app = FastAPI()
        self.app.include_router(anomalies_router.router, prefix="/anomalies")
        self.app.dependency_overrides[get_current_user] = lambda: TokenData(
            user_id="u1", email="u1@x.com", exp=datetime(2030, 1, 1)
        )
        self.client = _SyncAsgiClient(self.app)
        self.job_id = "anomaly-job"
        tables = _synthetic_tables()
        loaded = [(f"{name}.csv", b"", frame) for name, frame in tables.items()]
        payload = build_job_data(loaded)
        jm.create_job(self.job_id)
        jm.save_job_data(self.job_id, payload)

    def tearDown(self):
        self.client.close()
        jm.JOBS_DIR = self._orig_jobs_dir
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_anomalies_endpoint_lazy_cache_and_errors(self):
        first = self.client.get(f"/anomalies/jobs/{self.job_id}")
        self.assertEqual(first.status_code, 200, first.text)
        body = first.json()
        self.assertFalse(body["cached"])
        detector = body["anomalies"]["detector_report"]
        self.assertEqual(detector["detectors"], ["robust_z", "iqr", "stl_residual"])
        self.assertEqual(body["anomalies"]["bulk_orders_completed"], 1)
        self.assertIn("metrics", jm.get_job(self.job_id))
        self.assertNotIn("metrics", jm.get_job(self.job_id)["data"])

        second = self.client.get(f"/anomalies/jobs/{self.job_id}")
        self.assertEqual(second.status_code, 200, second.text)
        self.assertTrue(second.json()["cached"])
        self.assertEqual(second.json()["anomalies"], body["anomalies"])
        self.assertEqual(self.client.get("/anomalies/jobs/no-such-job").status_code, 404)

        legacy_id = "legacy-job"
        jm.create_job(legacy_id)
        jm.save_job_data(legacy_id, {
            "filename": "orders.csv",
            "data": {"order_id": ["O1"], "amount": [10]},
            "columns": ["order_id", "amount"],
            "rows": 1,
        })
        legacy = self.client.get(f"/anomalies/jobs/{legacy_id}")
        self.assertEqual(legacy.status_code, 422, legacy.text)
        self.assertIn("Missing required table", legacy.json()["detail"])
        self.assertNotIn("metrics", jm.get_job(legacy_id))


@unittest.skipUnless(DATA_DIR.is_dir() and GROUND_TRUTH.is_file(), "benchmark dataset not present")
class BenchmarkAnomalyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.structured, _ = run_benchmark_pipeline(DATA_DIR)
        cls.anomalies = cls.structured["metrics"]["anomalies"]
        cls.detector = cls.anomalies["detector_report"]

    def test_benchmark_tiktok_spike_flagged_by_all_three_detectors(self):
        tiktok = [
            item for item in self.detector["spend_anomalies"]
            if item["channel"] == "TikTok" and item["month"] == "2025-11"
        ]
        self.assertEqual(len(tiktok), 1)
        item = tiktok[0]
        self.assertEqual(set(item["methods"]), {"robust_z", "iqr", "stl_residual"})
        self.assertEqual(item["direction"], "spike")
        self.assertAlmostEqual(item["value"], 173440.71, places=1)
        self.assertGreater(item["robust_z"], 10)
        self.assertGreater(item["stl_residual_z"], 3.5)
        self.assertEqual(self.detector["summary"]["channels_checked"], 6)
        self.assertEqual(self.detector["summary"]["months_checked"], 36)
        self.assertEqual(self.detector["summary"]["spend_anomalies"], len(self.detector["spend_anomalies"]))
        self.assertIn("revenue_outliers", self.detector)
        self.assertIn("order_outliers", self.detector)

        # Existing rules-based TikTok anomaly fields stay unchanged.
        self.assertEqual(self.anomalies["tiktok_nov_2025_spend_usd"], 173440.71)
        self.assertEqual(self.anomalies["tiktok_nov_ratio_vs_median"], 12.0)
        self.assertEqual(self.anomalies["bulk_orders_completed"], 88)
        self.assertEqual(self.anomalies["bulk_revenue_usd"], 373327.07)

    def test_benchmark_report_section_has_detector_table(self):
        report = build_report(self.structured)
        section = next(s for s in report["sections"] if s["id"] == "anomalies")
        blocks = {block.get("id"): block for block in section["blocks"] if block.get("id")}
        self.assertIn("anomalies.spend_spikes", blocks)
        rows = blocks["anomalies.spend_spikes"]["rows"]
        self.assertEqual(rows[0]["channel"], "TikTok")
        self.assertEqual(rows[0]["month"], "2025-11")
        self.assertIn("robust_z", rows[0]["detectors"])
        markdown = render_markdown(report)
        self.assertIn("### Detected spend anomalies (robust z / IQR / STL residual)", markdown)
        self.assertIn("Anomaly detectors (robust_z, iqr, stl_residual)", markdown)
        self.assertNotIn("None", markdown)
        self.assertNotIn("nan", markdown.lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)