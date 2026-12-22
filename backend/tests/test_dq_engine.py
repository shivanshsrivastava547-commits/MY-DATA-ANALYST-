"""Self-eval tests for the deterministic DQ engine and its API.

Run from backend/:
    .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""

import asyncio
import os
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

import httpx
import pandas as pd
from fastapi import FastAPI

from app.core import dq_explain
from app.core import job_manager_file as jm
from app.core.dq_engine import build_dq_report, load_job_tables, run_dq
from app.core.security import TokenData, get_current_user
from app.routers import dq as dq_router
from app.routers import upload as upload_router

BENCHMARK_DIR = Path(__file__).resolve().parents[2] / "benchmark_harbor_hearth" / "data"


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


def _synthetic_tables():
    rows = 25
    customers = pd.DataFrame({
        "customer_id": [f"C{i}" for i in range(1, rows)] + ["C1"],
        "email": [f"u{i}@x.com" for i in range(1, rows)] + ["U1@X.COM "],
        "signup_date": [
            "2024-01-01", "15 Jan 2024", "2024/02/03", "2025-02-30", "bad", None,
        ] + ["2024-01-01"] * (rows - 6),
        "country": ["US", "us", "USA"] + ["Canada"] * (rows - 3),
        "loyalty_tier": ["Gold", "gold", "Gold", None] + ["Silver"] * (rows - 4),
        "age": [30, 999, 0, None] + [30] * (rows - 4),
    })
    orders = pd.DataFrame([
        ["O1", "C1", "2024-01-01", "completed", "USD", 0.0],
        ["O2", "C2", "2024-01-02", "completed", "USD", 0.0],
        ["O3", "C-ORPHAN", "2024-01-03", "completed", None, 0.0],
        ["O4", "C4", "2024-01-04", "completed", "USD", None],
        ["O2", "C2", "2024-01-02", "completed", "USD", 0.0],
        ["O5", "C5", "2025-02-30", "completed", "USD", 1.0],
        ["O6", "C6", "15 Jan 2024", "completed", "USD", 1.0],
        ["O7", "C7", "2024/02/10", "completed", "USD", 1.0],
    ], columns=["order_id", "customer_id", "order_date", "status", "currency", "shipping_fee"])
    products = pd.DataFrame({
        "product_id": ["P1", "P2"],
        "active": [True, False],
    })
    order_items = pd.DataFrame([
        ["O1", "P1", 1, 10.0, 0.0],
        ["O1", "P2", -1, 5.0, 10.0],
        ["O2", "P1", None, 0.0, 120.0],
        ["O2", "P-ORPHAN", 2, None, None],
    ], columns=["order_id", "product_id", "quantity", "unit_price", "discount_pct"])
    relationships = [
        {"from_table": "orders", "from_column": "customer_id",
         "to_table": "customers", "to_column": "customer_id", "confirmed": None},
        {"from_table": "order_items", "from_column": "product_id",
         "to_table": "products", "to_column": "product_id", "confirmed": None},
        {"from_table": "order_items", "from_column": "order_id",
         "to_table": "orders", "to_column": "order_id", "confirmed": None},
    ]
    tables = {
        "customers": customers,
        "orders": orders,
        "products": products,
        "order_items": order_items,
    }
    return tables, relationships


def _matching(report, issue, table, column=None, **details):
    found = [
        item for item in report["issues"]
        if item["issue"] == issue and item["table"] == table
        and (column is None or item["column"] == column)
        and all(item["details"].get(key) == value for key, value in details.items())
    ]
    return found


def _count(report, issue, table, column=None, **details):
    found = _matching(report, issue, table, column, **details)
    return sum(item["count"] for item in found)


class DqEngineTests(unittest.TestCase):
    def test_synthetic_detector_counts(self):
        tables, relationships = _synthetic_tables()
        report = run_dq(tables, relationships)

        self.assertEqual(report["summary"]["tables"], 4)
        self.assertEqual(len(report["issues"]), report["summary"]["issues"])

        # duplicates and keys
        self.assertEqual(_count(report, "duplicate_rows", "orders"), 1)
        self.assertEqual(_count(report, "duplicate_key", "customers", "email"), 1)
        self.assertEqual(_count(report, "duplicate_key", "customers", "customer_id"), 1)
        # FK source columns repeat legitimately and are not flagged as duplicate keys
        self.assertEqual(_matching(report, "duplicate_key", "order_items", "order_id"), [])

        # dates
        self.assertEqual(_count(report, "invalid_dates", "customers", "signup_date"), 3)
        self.assertEqual(_count(report, "invalid_dates", "orders", "order_date"), 1)
        mixed = _matching(report, "mixed_date_formats", "customers", "signup_date")[0]
        self.assertEqual(set(mixed["details"]["formats"]), {"YYYY-MM-DD", "DD Mon YYYY", "YYYY/MM/DD"})

        # missing, sentinels, ranges
        self.assertEqual(_count(report, "missing_values", "customers", "loyalty_tier"), 1)
        self.assertEqual(_count(report, "sentinel_value", "customers", "age", sentinel=999), 1)
        self.assertEqual(_count(report, "sentinel_value", "customers", "age", sentinel=0), 1)
        self.assertEqual(_count(report, "nonpositive_or_missing", "order_items", "quantity"), 2)
        self.assertEqual(_count(report, "nonpositive_or_missing", "order_items", "unit_price"), 2)
        self.assertEqual(_count(report, "out_of_range_percent", "order_items", "discount_pct"), 1)
        self.assertEqual(_count(report, "false_flag_rows", "products", "active"), 1)

        # labels
        labels = _matching(report, "inconsistent_labels", "customers", "country")[0]
        self.assertEqual(labels["details"]["raw_values"], 4)
        self.assertEqual(labels["details"]["normalized_values"], 3)

        # referential integrity
        orphan_orders = _matching(report, "orphan_reference", "orders", "customer_id")[0]
        self.assertEqual(orphan_orders["count"], 1)
        self.assertEqual(orphan_orders["details"]["target_table"], "customers")
        self.assertEqual(orphan_orders["samples"], ["C-ORPHAN"])
        self.assertEqual(_count(report, "orphan_reference", "order_items", "product_id"), 1)

        # rejected relationships are ignored
        rejected = [{**relationships[0], "confirmed": False}]
        self.assertEqual(_matching(run_dq(tables, rejected), "orphan_reference", "orders", "customer_id"), [])

    def test_load_job_tables_handles_multi_and_legacy_payloads(self):
        tables, _ = _synthetic_tables()
        multi_payload = {
            "primary_table": "order_items",
            "data": tables["order_items"].to_dict(orient="list"),
            "tables": {
                "customers": {
                    "primary": False,
                    "data": tables["customers"].to_dict(orient="list"),
                },
                "order_items": {"primary": True, "data": None},
            },
            "relationships": [],
        }
        loaded = load_job_tables(multi_payload)
        self.assertEqual(set(loaded), {"customers", "order_items"})
        self.assertEqual(len(loaded["order_items"]), 4)
        self.assertEqual(len(loaded["customers"]), 25)

        legacy = {
            "filename": "Orders (Q1).csv",
            "data": tables["orders"].to_dict(orient="list"),
        }
        legacy_loaded = load_job_tables(legacy)
        self.assertEqual(list(legacy_loaded), ["orders_q1"])
        self.assertEqual(len(legacy_loaded["orders_q1"]), 8)
        self.assertEqual(build_dq_report(legacy)["summary"]["tables"], 1)


class DqApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="dq_jobs_")
        self._orig_jobs_dir = jm.JOBS_DIR
        jm.JOBS_DIR = Path(self._tmp)
        self.app = FastAPI()
        self.app.include_router(upload_router.router, prefix="/upload")
        self.app.include_router(dq_router.router, prefix="/dq")
        self.app.dependency_overrides[get_current_user] = lambda: TokenData(
            user_id="u1", email="u1@x.com", exp=datetime(2030, 1, 1)
        )
        self.client = _SyncAsgiClient(self.app)

    def tearDown(self):
        self.client.close()
        jm.JOBS_DIR = self._orig_jobs_dir
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _upload_multi(self):
        files = [
            ("files", ("customers.csv", b"customer_id,email,signup_date\nC1,a@x.com,2024-01-01\nC2,b@x.com,bad\n", "text/csv")),
            ("files", ("orders.csv", b"order_id,customer_id,order_date,amount\nO1,C1,2024-01-01,10\nO2,C-ORPHAN,2025-02-30,20\n", "text/csv")),
        ]
        return self.client.post("/upload/multi", files=files)

    def test_upload_stores_dq_separate_from_job_data(self):
        response = self._upload_multi()
        self.assertEqual(response.status_code, 200, response.text)
        job_id = response.json()["job_id"]

        job = jm.get_job(job_id)
        self.assertIn("dq", job)
        self.assertNotIn("dq", job["data"])
        self.assertEqual(job["dq"]["summary"]["tables"], 2)
        self.assertEqual(_count(job["dq"], "orphan_reference", "orders", "customer_id"), 1)
        self.assertEqual(_count(job["dq"], "invalid_dates", "orders", "order_date"), 1)
        self.assertEqual(_count(job["dq"], "invalid_dates", "customers", "signup_date"), 1)

        fetched = self.client.get(f"/dq/jobs/{job_id}")
        self.assertEqual(fetched.status_code, 200, fetched.text)
        body = fetched.json()
        self.assertEqual(body["report"]["summary"]["issues"], job["dq"]["summary"]["issues"])
        self.assertIsNone(body["explanation"])
        self.assertEqual(self.client.get("/dq/jobs/missing-job").status_code, 404)

        # EDA progress saves replace job["data"] but must keep the raw DQ audit.
        jm.save_job_data(job_id, {"filename": "orders.csv", "data": {"order_id": ["O1"]}, "rows": 1})
        self.assertIn("dq", jm.get_job(job_id))
        self.assertNotIn("dq", jm.get_job(job_id)["data"])

    def test_legacy_job_gets_dq_computed_lazily(self):
        job_id = "legacy-job"
        jm.create_job(job_id)
        jm.save_job_data(job_id, {
            "filename": "orders.csv",
            "data": {"order_id": ["O1", "O2"], "amount": [10, -5]},
            "columns": ["order_id", "amount"],
            "rows": 2,
        })
        self.assertNotIn("dq", jm.get_job(job_id))
        response = self.client.get(f"/dq/jobs/{job_id}")
        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()["report"]
        self.assertEqual(report["tables"], [{"name": "orders", "rows": 2, "columns": 2}])
        self.assertEqual(_count(report, "negative_values", "orders", "amount"), 1)
        self.assertIn("dq", jm.get_job(job_id))

    def test_explain_uses_llm_only_for_explanation(self):
        job_id = self._upload_multi().json()["job_id"]
        stored_report = jm.get_job(job_id)["dq"]
        fake_text = (
            '{"summary": "There are 2 tables with 1 orphan order.", '
            '"table_notes": {"orders": "One orphan customer_id."}, '
            '"priority_fixes": ["Map C-ORPHAN to a valid customer."], "caveats": []}'
        )
        fake_client = SimpleNamespace(
            messages=SimpleNamespace(create=lambda **kwargs: (
                self.calls.append(kwargs) or SimpleNamespace(content=[SimpleNamespace(text=fake_text)])
            ))
        )
        self.calls = []
        with patch.object(dq_router, "is_llm_configured", return_value=True), \
                patch.object(dq_explain, "get_llm_client", return_value=fake_client), \
                patch.object(dq_explain, "get_llm_model", return_value="fake-model"):
            response = self.client.post(f"/dq/jobs/{job_id}/explain")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["explanation"]["model"], "fake-model")
        self.assertEqual(body["explanation"]["content"]["summary"], "There are 2 tables with 1 orphan order.")
        prompt = self.calls[0]["messages"][0]["content"]
        self.assertIn("Do not recount", prompt)
        self.assertIn('"orphan_reference"', prompt)
        self.assertEqual(jm.get_job(job_id)["dq_explanation"], body["explanation"])
        # Deterministic report is untouched by the LLM call.
        self.assertEqual(jm.get_job(job_id)["dq"]["issues"], stored_report["issues"])

        with patch.object(dq_router, "is_llm_configured", return_value=False):
            self.assertEqual(self.client.post(f"/dq/jobs/{job_id}/explain").status_code, 503)
        self.assertEqual(self.client.post("/dq/jobs/missing-job/explain").status_code, 404)

    def test_prompt_truncates_large_reports_without_changing_counts(self):
        report = {
            "summary": {"issues": 90},
            "tables": [{"name": "t", "rows": 10, "columns": 1}],
            "issues": [
                {"issue": "missing_values", "severity": "low", "table": "t",
                 "column": f"c{i}", "count": i, "pct_of_rows": 1.0, "details": {}, "samples": []}
                for i in range(1, 91)
            ],
        }
        prompt = dq_explain.build_dq_prompt(report)
        self.assertIn('"c70"', prompt)
        self.assertNotIn('"c71"', prompt)
        self.assertIn('"count": 70', prompt)


@unittest.skipUnless(BENCHMARK_DIR.is_dir(), "benchmark dataset not present")
class BenchmarkDqTests(unittest.TestCase):
    def test_harbor_hearth_expected_dq_counts(self):
        from app.agents.file_processor import read_table
        from app.core.multi_table import build_job_data

        loaded = []
        for csv_path in sorted(BENCHMARK_DIR.glob("*.csv")):
            content = csv_path.read_bytes()
            loaded.append((csv_path.name, content, read_table(content, csv_path.name)))
        payload = build_job_data(loaded)
        frames = {name: df for name, (_, _, df) in zip(payload["tables"].keys(), loaded)}
        report = run_dq(frames, payload["relationships"])

        expected = [
            ("duplicate_key", "customers", "email", 826, {}),
            ("invalid_dates", "customers", "signup_date", 45, {}),
            ("duplicate_rows", "orders", None, 150, {}),
            ("orphan_reference", "orders", "customer_id", 528, {}),
            ("missing_values", "orders", "currency", 5, {}),
            ("missing_values", "orders", "shipping_fee", 19, {}),
            ("missing_values", "customers", "loyalty_tier", 1727, {}),
            ("missing_values", "customers", "age", 1214, {}),
            ("sentinel_value", "customers", "age", 96, {"sentinel": 999}),
            ("sentinel_value", "customers", "age", 44, {"sentinel": 0}),
            ("nonpositive_or_missing", "order_items", "quantity", 22, {}),
            ("nonpositive_or_missing", "order_items", "unit_price", 15, {}),
            ("orphan_reference", "order_items", "product_id", 6, {}),
            ("missing_values", "order_items", "discount_pct", 10, {}),
            ("invalid_dates", "support_tickets", "created_at", 6, {}),
            ("missing_values", "support_tickets", "resolution_hours", 417, {}),
            ("missing_values", "support_tickets", "csat", 2709, {}),
            ("false_flag_rows", "products", "active", 26, {}),
        ]
        for issue, table, column, value, details in expected:
            with self.subTest(issue=issue, table=table, column=column):
                actual = _count(report, issue, table, column, **details)
                tolerance = max(0.0, value * 0.05)
                self.assertLessEqual(abs(actual - value), tolerance, f"{actual} vs {value}")

        # invalid order dates: ground truth 35, raw rows including blanks are 36
        self.assertLessEqual(abs(_count(report, "invalid_dates", "orders", "order_date") - 35), 1.75)

        country = _matching(report, "inconsistent_labels", "customers", "country")[0]
        channel = _matching(report, "inconsistent_labels", "customers", "acquisition_channel")[0]
        tier = _matching(report, "inconsistent_labels", "customers", "loyalty_tier")[0]
        self.assertEqual(country["details"]["raw_values"], 15)
        self.assertEqual(channel["details"]["raw_values"], 26)
        self.assertEqual((tier["details"]["raw_values"], tier["details"]["normalized_values"]), (6, 3))
        for table, column, expected_formats in (
            ("customers", "signup_date", 4),
            ("orders", "order_date", 4),
            ("support_tickets", "created_at", 3),
        ):
            mixed = _matching(report, "mixed_date_formats", table, column)[0]
            self.assertEqual(len(mixed["details"]["formats"]), expected_formats)


if __name__ == "__main__":
    unittest.main(verbosity=2)
