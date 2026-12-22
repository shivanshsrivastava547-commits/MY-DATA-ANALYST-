"""Self-eval tests for the time-series forecasting module.

Run from backend/:
    .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""

import asyncio
import json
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
from fastapi import FastAPI

from app.core import job_manager_file as jm
from app.core.forecast import METHOD_KEYS, build_forecast_section
from app.core.metric_engine import compute_metrics, unwrap_metrics
from app.core.multi_table import build_job_data
from app.core.security import TokenData, get_current_user
from app.routers import forecast as forecast_router

try:
    from test_metrics_engine import _synthetic_tables
except ImportError:  # running as tests.test_forecast
    from tests.test_metrics_engine import _synthetic_tables

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.report_builder import build_report, render_markdown
from evals.pipeline import run_benchmark_pipeline

BENCHMARK_DIR = ROOT / "benchmark_harbor_hearth"
DATA_DIR = BENCHMARK_DIR / "data"
GROUND_TRUTH = BENCHMARK_DIR / "ground_truth.json"
EXPECTED_MD = BENCHMARK_DIR / "EXPECTED_ANALYSIS.md"

MONTHS_3Y = [f"{year}-{month:02d}" for year in (2023, 2024, 2025) for month in range(1, 13)]
SEASONAL = {
    1: 120.0, 2: 80.0, 3: 100.0, 4: 110.0, 5: 120.0, 6: 130.0,
    7: 140.0, 8: 130.0, 9: 120.0, 10: 110.0, 11: 100.0, 12: 160.0,
}


def _monthly(values):
    return [{"month": month, "revenue_usd": float(value)} for month, value in zip(MONTHS_3Y, values)]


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


class ForecastModuleTests(unittest.TestCase):
    def test_exact_seasonal_pattern_all_baselines_and_zero_backtest_error(self):
        section = build_forecast_section(_monthly([SEASONAL[i % 12 + 1] for i in range(36)]))

        self.assertEqual(section["target"], {
            "label": "Q1 2026",
            "year": 2026,
            "quarter": 1,
            "months": ["2026-01", "2026-02", "2026-03"],
        })
        self.assertEqual(section["history"]["months"], 36)
        self.assertEqual(section["history"]["start"], "2023-01")
        self.assertEqual(section["history"]["end"], "2025-12")
        self.assertEqual(set(section["methods"]), set(METHOD_KEYS))

        for key, item in section["methods"].items():
            self.assertAlmostEqual(item["forecast_usd"], 300.0, places=2, msg=key)
            self.assertEqual([row["month"] for row in item["monthly"]], ["2026-01", "2026-02", "2026-03"])
            self.assertAlmostEqual(sum(row["revenue_usd"] for row in item["monthly"]), 300.0, places=2)
        ets_params = section["methods"]["ets"]["params"]
        self.assertEqual(set(ets_params), {"alpha", "beta", "gamma"})
        for value in ets_params.values():
            self.assertGreater(value, 0)
            self.assertLessEqual(value, 1)
        self.assertIn("slope_usd_per_month", section["methods"]["linear_trend_seasonality"])

        backtest = section["backtest"]
        self.assertEqual(backtest["min_train_months"], 24)
        self.assertEqual(backtest["folds"], 12)
        self.assertEqual(backtest["horizon_months"], 1)
        for key in METHOD_KEYS:
            metrics = backtest["metrics"][key]
            self.assertEqual(metrics["folds"], 12)
            self.assertEqual(metrics["wape_pct"], 0.0)
            self.assertEqual(metrics["mape_pct"], 0.0)
            self.assertEqual(metrics["mae_usd"], 0.0)
            self.assertEqual(metrics["rmse_usd"], 0.0)

        selected = section["selected"]
        self.assertEqual(selected["method"], "seasonal_naive")
        self.assertAlmostEqual(selected["forecast_usd"], 300.0, places=2)
        self.assertEqual(selected["wape_pct"], 0.0)
        self.assertEqual(selected["mape_pct"], 0.0)

        interval = section["prediction_interval"]
        self.assertEqual(interval["method"], "seasonal_naive")
        self.assertEqual(interval["residual_std_usd"], 0.0)
        self.assertEqual([level["level_pct"] for level in interval["levels"]], [80, 95])
        for level in interval["levels"]:
            self.assertEqual(level["lower_usd"], 300.0)
            self.assertEqual(level["upper_usd"], 300.0)
            self.assertEqual(len(level["monthly"]), 3)
            monthly = {row["month"]: row for row in level["monthly"]}
            self.assertEqual(monthly["2026-01"]["forecast_usd"], 120.0)
            self.assertEqual(monthly["2026-02"]["forecast_usd"], 80.0)
            self.assertEqual(monthly["2026-03"]["forecast_usd"], 100.0)

        json.dumps(section, allow_nan=False)

    def test_trend_seasonality_backtest_intervals_and_sparse_series(self):
        values = [
            500.0 + 12.0 * index + 3.0 * SEASONAL[index % 12 + 1]
            + (30.0 if index % 5 == 0 else -7.5)
            for index in range(36)
        ]
        section = build_forecast_section(_monthly(values))
        backtest = section["backtest"]
        self.assertEqual(backtest["folds"], 12)
        best_key = min(
            METHOD_KEYS,
            key=lambda key: backtest["metrics"][key]["wape_pct"],
        )
        self.assertEqual(backtest["best_method"], best_key)
        self.assertEqual(section["selected"]["method"], best_key)
        for key in METHOD_KEYS:
            metrics = backtest["metrics"][key]
            self.assertGreaterEqual(metrics["wape_pct"], 0.0)
            self.assertGreaterEqual(metrics["mape_pct"], 0.0)
            self.assertGreaterEqual(metrics["mae_usd"], 0.0)
            self.assertGreaterEqual(metrics["rmse_usd"], 0.0)
            self.assertEqual(metrics["folds"], 12)
            self.assertGreaterEqual(metrics["mape_nonzero_folds"], 1)
            self.assertGreater(section["methods"][key]["forecast_usd"], 0.0)

        levels = section["prediction_interval"]["levels"]
        self.assertEqual([level["level_pct"] for level in levels], [80, 95])
        low80, high80 = levels[0]["lower_usd"], levels[0]["upper_usd"]
        low95, high95 = levels[1]["lower_usd"], levels[1]["upper_usd"]
        selected_value = section["selected"]["forecast_usd"]
        self.assertGreater(section["prediction_interval"]["residual_std_usd"], 0)
        self.assertLessEqual(low95, low80)
        self.assertLessEqual(low80, selected_value)
        self.assertLessEqual(selected_value, high80)
        self.assertLessEqual(high80, high95)
        self.assertGreater(high95 - low95, high80 - low80)
        for level in levels:
            for row in level["monthly"]:
                self.assertLessEqual(row["lower_usd"], row["forecast_usd"])
                self.assertLessEqual(row["forecast_usd"], row["upper_usd"])
                self.assertGreaterEqual(row["lower_usd"], 0.0)

        # Short and all-zero histories must degrade gracefully.
        short = build_forecast_section([
            {"month": f"2025-{month:02d}", "revenue_usd": float(month * 10)}
            for month in range(1, 7)
        ])
        self.assertEqual(set(short["methods"]), set(METHOD_KEYS))
        self.assertEqual(len(short["prediction_interval"]["levels"]), 2)
        self.assertIn(short["selected"]["method"], METHOD_KEYS)

        zeros = build_forecast_section(_monthly([0.0] * 36))
        self.assertEqual(zeros["selected"]["forecast_usd"], 0.0)
        for key in METHOD_KEYS:
            self.assertIsNone(zeros["backtest"]["metrics"][key]["wape_pct"])
            self.assertIsNone(zeros["backtest"]["metrics"][key]["mape_pct"])
        self.assertEqual(zeros["prediction_interval"]["residual_std_usd"], 0.0)


class ForecastEngineTests(unittest.TestCase):
    def test_metric_engine_keeps_legacy_fields_and_traces_timeseries(self):
        tables = _synthetic_tables()
        report = compute_metrics(tables)
        values = report["values"]
        forecast = values["forecast"]

        # Existing benchmark fields stay intact.
        self.assertEqual(forecast["q1_2025_actual_usd"], 220.0)
        self.assertEqual(forecast["q4_2024_actual_usd"], 100.0)
        self.assertEqual(forecast["q4_2025_actual_usd"], 200.0)
        self.assertEqual(forecast["q1_2026_reference_usd"], 440.0)
        self.assertEqual(forecast["q1_2026_simple_yoy_usd"], 184.4)
        self.assertEqual(forecast["acceptance_range_usd"], [387.2, 492.8])
        self.assertIn("184.4", forecast["method"])

        timeseries = forecast["timeseries"]
        self.assertEqual(set(timeseries["methods"]), set(METHOD_KEYS))
        self.assertEqual(timeseries["backtest"]["folds"], 12)
        self.assertEqual([level["level_pct"] for level in timeseries["prediction_interval"]["levels"]], [80, 95])
        self.assertEqual(unwrap_metrics(report["metrics"]), values)

        trace_root = report["metrics"]["forecast"]["timeseries"]
        leaves = list(_numeric_leaves(trace_root))
        self.assertGreater(len(leaves), 50)
        bare = [path for path, node in leaves if not isinstance(node, dict)]
        self.assertEqual(bare, [])
        for _, node in leaves:
            self.assertEqual(set(node), {"value", "rule", "query", "version"})
            self.assertEqual(node["rule"], "forecast.timeseries")
            self.assertEqual(node["version"], "harbor_hearth@1.0.0")
            self.assertIn("forecast module", node["query"])
        selected_trace = trace_root["selected"]["forecast_usd"]
        self.assertAlmostEqual(selected_trace["value"], timeseries["selected"]["forecast_usd"], places=2)


class ForecastApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="forecast_jobs_")
        self._orig_jobs_dir = jm.JOBS_DIR
        jm.JOBS_DIR = Path(self._tmp)
        self.app = FastAPI()
        self.app.include_router(forecast_router.router, prefix="/forecast")
        self.app.dependency_overrides[get_current_user] = lambda: TokenData(
            user_id="u1", email="u1@x.com", exp=datetime(2030, 1, 1)
        )
        self.client = _SyncAsgiClient(self.app)
        self.job_id = "forecast-job"
        tables = _synthetic_tables()
        loaded = [(f"{name}.csv", b"", frame) for name, frame in tables.items()]
        self.payload = build_job_data(loaded)
        jm.create_job(self.job_id)
        jm.save_job_data(self.job_id, self.payload)

    def tearDown(self):
        self.client.close()
        jm.JOBS_DIR = self._orig_jobs_dir
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_forecast_endpoint_lazy_cache_and_errors(self):
        self.assertNotIn("metrics", jm.get_job(self.job_id))
        first = self.client.get(f"/forecast/jobs/{self.job_id}")
        self.assertEqual(first.status_code, 200, first.text)
        body = first.json()
        self.assertFalse(body["cached"])
        forecast = body["forecast"]
        self.assertEqual(forecast["q1_2026_reference_usd"], 440.0)
        self.assertEqual(set(forecast["timeseries"]["methods"]), set(METHOD_KEYS))
        self.assertEqual(forecast["timeseries"]["backtest"]["folds"], 12)
        self.assertIn("metrics", jm.get_job(self.job_id))
        self.assertNotIn("metrics", jm.get_job(self.job_id)["data"])

        second = self.client.get(f"/forecast/jobs/{self.job_id}")
        self.assertEqual(second.status_code, 200, second.text)
        self.assertTrue(second.json()["cached"])
        self.assertEqual(second.json()["forecast"], forecast)
        self.assertEqual(
            self.client.get(f"/forecast/jobs/{self.job_id}?ruleset=missing").status_code, 404
        )
        self.assertEqual(self.client.get("/forecast/jobs/no-such-job").status_code, 404)

        legacy_id = "legacy-job"
        jm.create_job(legacy_id)
        jm.save_job_data(legacy_id, {
            "filename": "orders.csv",
            "data": {"order_id": ["O1"], "amount": [10]},
            "columns": ["order_id", "amount"],
            "rows": 1,
        })
        legacy = self.client.get(f"/forecast/jobs/{legacy_id}")
        self.assertEqual(legacy.status_code, 422, legacy.text)
        self.assertIn("Missing required table", legacy.json()["detail"])
        self.assertNotIn("metrics", jm.get_job(legacy_id))


@unittest.skipUnless(DATA_DIR.is_dir() and GROUND_TRUTH.is_file(), "benchmark dataset not present")
class BenchmarkForecastTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.structured, _ = run_benchmark_pipeline(DATA_DIR)
        cls.forecast = cls.structured["metrics"]["forecast"]
        cls.timeseries = cls.forecast["timeseries"]

    def test_benchmark_q1_2026_baselines_backtest_and_intervals(self):
        self.assertEqual(self.forecast["q1_2025_actual_usd"], 956405.41)
        self.assertEqual(self.forecast["q1_2026_reference_usd"], 963690.93)
        self.assertEqual(self.forecast["acceptance_range_usd"], [848048.01, 1079333.84])
        self.assertAlmostEqual(self.timeseries["history"]["total_revenue_usd"], 7897329.43, places=1)
        self.assertEqual(self.timeseries["target"]["months"], ["2026-01", "2026-02", "2026-03"])

        methods = self.timeseries["methods"]
        self.assertEqual(set(methods), set(METHOD_KEYS))
        self.assertAlmostEqual(methods["seasonal_naive"]["forecast_usd"], 956405.41, places=2)
        for key in METHOD_KEYS:
            self.assertGreater(methods[key]["forecast_usd"], 0)
            self.assertGreaterEqual(len(methods[key]["monthly"]), 3)
            self.assertAlmostEqual(
                sum(row["revenue_usd"] for row in methods[key]["monthly"]),
                methods[key]["forecast_usd"],
                places=1,
            )

        backtest = self.timeseries["backtest"]
        self.assertEqual(backtest["folds"], 12)
        self.assertEqual(backtest["min_train_months"], 24)
        self.assertEqual(backtest["horizon_months"], 1)
        for key in METHOD_KEYS:
            metrics = backtest["metrics"][key]
            self.assertEqual(metrics["folds"], 12)
            self.assertGreater(metrics["wape_pct"], 0)
            self.assertGreater(metrics["mape_pct"], 0)
            self.assertGreater(metrics["mae_usd"], 0)
            self.assertGreater(metrics["rmse_usd"], 0)
        best = backtest["best_method"]
        self.assertEqual(
            best,
            min(METHOD_KEYS, key=lambda key: backtest["metrics"][key]["wape_pct"]),
        )
        self.assertEqual(self.timeseries["selected"]["method"], best)

        selected = self.timeseries["selected"]
        levels = self.timeseries["prediction_interval"]["levels"]
        self.assertEqual([level["level_pct"] for level in levels], [80, 95])
        self.assertEqual(self.timeseries["prediction_interval"]["method"], best)
        low80, high80 = levels[0]["lower_usd"], levels[0]["upper_usd"]
        low95, high95 = levels[1]["lower_usd"], levels[1]["upper_usd"]
        self.assertLessEqual(low95, low80)
        self.assertLessEqual(low80, selected["forecast_usd"])
        self.assertLessEqual(selected["forecast_usd"], high80)
        self.assertLessEqual(high80, high95)
        self.assertGreater(high95 - low95, high80 - low80)
        json.dumps(self.forecast, allow_nan=False)

    def test_benchmark_report_forecast_section_contains_new_blocks(self):
        report = build_report(self.structured)
        forecast_section = next(section for section in report["sections"] if section["id"] == "forecast")
        blocks = {block.get("id"): block for block in forecast_section["blocks"] if block.get("id")}
        self.assertIn("forecast.values", blocks)
        self.assertIn("forecast.baselines", blocks)
        self.assertIn("forecast.intervals", blocks)
        self.assertIn("forecast_baselines", blocks)
        self.assertEqual(len(blocks["forecast.baselines"]["rows"]), 3)
        self.assertEqual(len(blocks["forecast.intervals"]["rows"]), 2)
        self.assertEqual(blocks["forecast_baselines"]["chart_type"], "bar")

        markdown = render_markdown(report)
        self.assertIn("### Time-series baselines (Q1 2026)", markdown)
        self.assertIn("### Prediction intervals (selected baseline)", markdown)
        self.assertIn("Rolling one-step backtest (12 folds) WAPE / MAPE:", markdown)
        self.assertIn("Selected by lowest backtest WAPE:", markdown)
        self.assertNotIn("None", markdown)
        self.assertNotIn("nan", markdown.lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)