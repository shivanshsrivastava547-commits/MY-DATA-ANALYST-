"""Self-eval tests for post-cleaning validation gates.

Run from backend/:
    .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""

import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

import pandas as pd

from app.core import validation
from app.core.validation import ValidationGateError, assert_validation_gates, run_validation_gates

try:
    from test_metrics_engine import _synthetic_tables
except ImportError:  # running as tests.test_validation
    from tests.test_metrics_engine import _synthetic_tables

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "benchmark_harbor_hearth" / "data"


class ValidationGateTests(unittest.TestCase):
    def test_synthetic_and_benchmark_pass_all_gates(self):
        report = run_validation_gates(_synthetic_tables())
        self.assertTrue(report["passed"])
        self.assertEqual(report["summary"], {"total": 5, "passed": 5, "failed": 0})
        self.assertEqual(report["ruleset"], "harbor_hearth")
        gates = {gate["id"]: gate for gate in report["gates"]}
        self.assertEqual(set(gates), {
            "no_invalid_dates",
            "no_orphan_fk_in_customer_metrics",
            "revenue_reconciliation",
            "unique_order_ids",
            "valid_line_items",
        })
        self.assertEqual(gates["no_invalid_dates"]["details"]["invalid_order_dates_remaining"], 0)
        self.assertEqual(gates["no_orphan_fk_in_customer_metrics"]["details"]["orphan_orders_excluded_from_customer_metrics"], 1)
        self.assertEqual(gates["revenue_reconciliation"]["details"]["completed_orders"], 16)
        self.assertEqual(gates["revenue_reconciliation"]["details"]["monthly_order_counts_sum"], 16)
        self.assertEqual(gates["revenue_reconciliation"]["details"]["max_order_component_diff_usd"], 0.0)
        self.assertEqual(gates["unique_order_ids"]["details"]["duplicate_order_ids"], 0)
        json.dumps(report, allow_nan=False)
        self.assertEqual(assert_validation_gates(_synthetic_tables())["passed"], True)

    @unittest.skipUnless(DATA_DIR.is_dir(), "benchmark dataset not present")
    def test_benchmark_cleaned_tables_pass_all_gates(self):
        from app.agents.file_processor import read_table
        from app.core.multi_table import build_job_data

        loaded = []
        for path in sorted(DATA_DIR.glob("*.csv")):
            content = path.read_bytes()
            loaded.append((path.name, content, read_table(content, path.name)))
        payload = build_job_data(loaded)
        frames = {name: df for name, (_, _, df) in zip(payload["tables"].keys(), loaded)}
        report = run_validation_gates(frames)
        self.assertTrue(report["passed"])
        self.assertEqual(report["summary"], {"total": 5, "passed": 5, "failed": 0})
        gates = {gate["id"]: gate for gate in report["gates"]}
        self.assertEqual(gates["no_invalid_dates"]["details"]["invalid_order_dates_remaining"], 0)
        self.assertEqual(gates["no_orphan_fk_in_customer_metrics"]["details"]["orphan_orders_excluded_from_customer_metrics"], 528)
        self.assertEqual(gates["no_orphan_fk_in_customer_metrics"]["details"]["missing_non_orphan_customer_ids"], 0)
        self.assertEqual(gates["no_orphan_fk_in_customer_metrics"]["details"]["orphan_ids_leaked_into_customer_scope"], 0)
        revenue = gates["revenue_reconciliation"]["details"]
        self.assertEqual(revenue["completed_orders"], 36808)
        self.assertEqual(revenue["monthly_order_counts_sum"], 36808)
        self.assertEqual(revenue["completed_revenue_usd"], 7897329.42)
        self.assertEqual(revenue["max_order_component_diff_usd"], 0.0)
        self.assertEqual(gates["unique_order_ids"]["details"]["duplicate_order_ids"], 0)
        self.assertEqual(gates["valid_line_items"]["details"]["rows"], 83589)

    def test_failing_gates_return_details_and_raise(self):
        bad_orders = pd.DataFrame({
            "id": ["O1", "O1"],
            "order_dt": [pd.Timestamp("2025-01-01"), pd.NaT],
            "month": ["2025-01", "2025-01"],
            "status": ["completed", "completed"],
            "customer_mapped": ["C-MISSING", "C1"],
            "is_orphan": [False, True],
            "item_rev_usd": [10.0, 10.0],
            "shipping_usd": [0.0, 0.0],
            "revenue_usd": [10.0, 5.0],
        })
        bad_items = pd.DataFrame({
            "order_id": ["O1", "O1"],
            "order_dt": [pd.Timestamp("2025-01-01"), pd.NaT],
            "status": ["completed", "completed"],
            "qty": [1.0, 0.0],
            "price": [10.0, 0.0],
            "discount": [0.0, 150.0],
        })
        fake_engine = SimpleNamespace(
            rules={"name": "test_rules", "statuses": {"revenue": ["completed"]}},
            orders=bad_orders,
            items=bad_items,
            valid_customer_ids={"C1"},
        )
        with patch.object(
            validation, "prepare_engine",
            return_value=(fake_engine, fake_engine.rules, Path("fake.yaml")),
        ):
            report = run_validation_gates({})
        self.assertFalse(report["passed"])
        self.assertEqual(report["summary"]["total"], 5)
        self.assertEqual(report["summary"]["passed"], 0)
        self.assertEqual(report["summary"]["failed"], 5)
        gates = {gate["id"]: gate for gate in report["gates"]}
        self.assertEqual(gates["no_invalid_dates"]["details"]["invalid_order_dates_remaining"], 1)
        self.assertEqual(gates["no_invalid_dates"]["details"]["invalid_item_order_dates_remaining"], 1)
        orphan = gates["no_orphan_fk_in_customer_metrics"]["details"]
        self.assertEqual(orphan["missing_non_orphan_customer_ids"], 1)
        self.assertEqual(orphan["orphan_ids_leaked_into_customer_scope"], 1)
        self.assertEqual(orphan["orphan_orders_excluded_from_customer_metrics"], 1)
        self.assertEqual(gates["revenue_reconciliation"]["details"]["max_order_component_diff_usd"], 5.0)
        self.assertEqual(gates["unique_order_ids"]["details"]["duplicate_order_ids"], 1)
        self.assertEqual(gates["valid_line_items"]["details"]["invalid_quantity"], 1)
        self.assertEqual(gates["valid_line_items"]["details"]["invalid_price"], 1)
        self.assertEqual(gates["valid_line_items"]["details"]["invalid_discount"], 1)

        with patch.object(
            validation, "prepare_engine",
            return_value=(fake_engine, fake_engine.rules, Path("fake.yaml")),
        ):
            with self.assertRaises(ValidationGateError) as ctx:
                assert_validation_gates({})
        self.assertEqual(ctx.exception.report["summary"]["failed"], 5)
        message = str(ctx.exception)
        for gate_id in (
            "no_invalid_dates", "no_orphan_fk_in_customer_metrics",
            "revenue_reconciliation", "unique_order_ids", "valid_line_items",
        ):
            self.assertIn(gate_id, message)


if __name__ == "__main__":
    unittest.main(verbosity=2)