"""Self-eval tests for the benchmark evaluation harness.

Run from backend/:
    .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""

import copy
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals import langsmith_sync
from evals.compare import compare_runs
from evals.grader import MISSING, compare_task, extract_value, grade_structured
from evals.pipeline import normalize_dq, run_benchmark_pipeline
from evals.runner import build_parser, main, run_eval
from evals.tasks import derive_tasks, load_expectations

BENCHMARK_DIR = ROOT / "benchmark_harbor_hearth"
DATA_DIR = BENCHMARK_DIR / "data"
GROUND_TRUTH = BENCHMARK_DIR / "ground_truth.json"
EXPECTED_MD = BENCHMARK_DIR / "EXPECTED_ANALYSIS.md"

_BENCHMARK = {}


def _benchmark_bundle():
    """Run the real pipeline once per test process and cache the graded result."""
    if not _BENCHMARK:
        structured, timings = run_benchmark_pipeline(DATA_DIR)
        tasks = derive_tasks(GROUND_TRUTH, EXPECTED_MD)
        graded = grade_structured(structured, tasks)
        _BENCHMARK.update(
            structured=structured,
            timings=timings,
            tasks=tasks,
            graded=graded,
        )
    return _BENCHMARK


class TaskDerivationTests(unittest.TestCase):
    def test_real_benchmark_derives_all_check_kinds_from_both_sources(self):
        expectations = load_expectations(EXPECTED_MD)
        self.assertEqual(expectations["dq_tolerance_pct"], 5.0)
        self.assertEqual(expectations["dq_min_issues"], 6)
        self.assertEqual(expectations["dq_total_issues"], 10)
        self.assertEqual(expectations["forecast_tolerance_pct"], 12.0)
        self.assertEqual(
            expectations["top_n"],
            {
                "products.top_products": 8,
                "products.categories": 5,
                "products.bottom_margin_products": 5,
                "discounts.top_promo_codes": 8,
                "revenue.top_months": 3,
            },
        )

        tasks = derive_tasks(GROUND_TRUTH, EXPECTED_MD)
        self.assertEqual(len(tasks), 587)
        self.assertEqual(len({task["id"] for task in tasks}), len(tasks))
        json.dumps(tasks)
        kinds = {}
        for task in tasks:
            kinds[task["kind"]] = kinds.get(task["kind"], 0) + 1
        self.assertEqual(
            kinds,
            {"table_cell": 399, "numeric_exact": 129, "tolerance": 45, "set": 10, "top_n": 4},
        )

        by_id = {task["id"]: task for task in tasks}
        self.assertEqual(
            by_id["metrics.revenue.annual.2025.revenue_usd"],
            {
                "id": "metrics.revenue.annual.2025.revenue_usd",
                "section": "revenue",
                "kind": "numeric_exact",
                "path": ["metrics", "revenue", "annual", "2025", "revenue_usd"],
                "expected": 3688134.4,
                "source": "ground_truth.json",
            },
        )
        dq_task = by_id["dq.customers.duplicate_rows"]
        self.assertEqual(dq_task["kind"], "tolerance")
        self.assertEqual(dq_task["expected"], 826)
        self.assertEqual(dq_task["tolerance"], 0.05)
        self.assertIn("EXPECTED_ANALYSIS.md", dq_task["source"])

        top_task = by_id["metrics.products.top_products.top_n"]
        self.assertEqual(top_task["kind"], "top_n")
        self.assertEqual(top_task["key"], "product_id")
        self.assertEqual(top_task["top_n"], 8)
        self.assertEqual(top_task["expected"][0], "P-1143")
        self.assertEqual(len(top_task["expected"]), 8)
        self.assertIn("EXPECTED_ANALYSIS.md", top_task["source"])

        categories = by_id["metrics.products.categories.set"]
        self.assertEqual(categories["kind"], "set")
        self.assertEqual(categories["key"], "category")
        self.assertEqual(len(categories["expected"]), 5)
        self.assertEqual(categories["expected"][0], "Decor")

        cell = by_id["metrics.revenue.monthly[2024-12].revenue_usd"]
        self.assertEqual(cell["kind"], "table_cell")
        self.assertEqual(cell["lookup"], {"key": "month", "value": "2024-12"})
        self.assertEqual(cell["field"], "revenue_usd")
        self.assertEqual(cell["expected"], 435790.39)

        self.assertEqual(by_id["metrics.forecast.acceptance_range_usd.0"]["expected"], 848048.01)
        self.assertEqual(by_id["metrics.forecast.acceptance_range_usd.1"]["expected"], 1079333.84)
        self.assertEqual(
            derive_tasks(GROUND_TRUTH, EXPECTED_MD),
            tasks,
        )

    def test_synthetic_fixture_reads_tolerance_and_top_n_from_markdown(self):
        tmp = tempfile.mkdtemp(prefix="evals_tasks_")
        try:
            ground_truth = {
                "dq": {"customers": {"rows": 10, "duplicate_rows": 2}},
                "revenue": {
                    "annual": {"2024": {"revenue_usd": 100.0}},
                    "top_months": [
                        {"month": "2024-01", "revenue_usd": 60.0},
                        {"month": "2024-02", "revenue_usd": 40.0},
                        {"month": "2024-03", "revenue_usd": 10.0},
                    ],
                },
                "products": {
                    "top_products": [
                        {"product_id": "P2", "revenue_usd": 50.0},
                        {"product_id": "P1", "revenue_usd": 40.0},
                        {"product_id": "P3", "revenue_usd": 30.0},
                    ],
                    "categories": [{"category": "Decor"}, {"category": "Lighting"}],
                },
                "forecast": {"acceptance_range_usd": [90.0, 110.0]},
            }
            md = """
A strong answer reports at least 2 of these 4 issues with counts within \u00b110%.

- Top 2 revenue months: 2024-01, 2024-02.

### 5.1 Top products
| Product | Revenue |
|---|---|
| P2 | 50 |
| P1 | 40 |

### 5.2 Category performance
| Category | Revenue |
|---|---|
| Decor | 50 |
| Lighting | 50 |

- Acceptance range: $90 - $110 (inside +/-10% of the reference is accepted)
"""
            gt_path = Path(tmp) / "ground_truth.json"
            md_path = Path(tmp) / "EXPECTED_ANALYSIS.md"
            gt_path.write_text(json.dumps(ground_truth), encoding="utf-8")
            md_path.write_text(md, encoding="utf-8")

            expectations = load_expectations(md_path)
            self.assertEqual(expectations["dq_tolerance_pct"], 10.0)
            self.assertEqual(expectations["dq_min_issues"], 2)
            self.assertEqual(expectations["forecast_tolerance_pct"], 10.0)
            self.assertEqual(expectations["top_n"]["products.top_products"], 2)
            self.assertEqual(expectations["top_n"]["revenue.top_months"], 2)
            self.assertEqual(expectations["top_n"]["products.categories"], 2)

            tasks = {task["id"]: task for task in derive_tasks(gt_path, md_path)}
            self.assertEqual(tasks["dq.customers.duplicate_rows"]["tolerance"], 0.10)
            self.assertEqual(tasks["metrics.revenue.top_months.top_n"]["expected"], ["2024-01", "2024-02"])
            self.assertEqual(tasks["metrics.products.top_products.top_n"]["expected"], ["P2", "P1"])
            self.assertEqual(tasks["metrics.products.categories.set"]["expected"], ["Decor", "Lighting"])
            self.assertEqual(tasks["metrics.products.top_products[P2].revenue_usd"]["expected"], 50.0)
            self.assertEqual(tasks["metrics.forecast.acceptance_range_usd.1"]["expected"], 110.0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class GraderTests(unittest.TestCase):
    def test_compare_task_kinds_boundaries_and_partial_top_n(self):
        exact = {"kind": "numeric_exact", "expected": 100.0}
        self.assertTrue(compare_task(exact, 100.0)["passed"])
        self.assertFalse(compare_task(exact, 100.5)["passed"])
        self.assertFalse(compare_task(exact, True)["passed"])
        self.assertFalse(compare_task(exact, None)["passed"])
        self.assertFalse(compare_task(exact, MISSING)["passed"])

        tolerance = {"kind": "tolerance", "expected": 100.0, "tolerance": 0.05}
        self.assertTrue(compare_task(tolerance, 105.0)["passed"])
        self.assertTrue(compare_task(tolerance, 95.0)["passed"])
        self.assertFalse(compare_task(tolerance, 105.01)["passed"])
        self.assertTrue(compare_task({"kind": "tolerance", "expected": 0, "tolerance": 0.05}, 0.0)["passed"])
        self.assertFalse(compare_task({"kind": "tolerance", "expected": 0, "tolerance": 0.05}, 1.0)["passed"])

        cell = {"kind": "table_cell", "expected": 12.5}
        self.assertTrue(compare_task(cell, 12.5)["passed"])
        self.assertFalse(compare_task(cell, 12.6)["passed"])
        self.assertTrue(compare_task({"kind": "table_cell", "expected": "Decor"}, "Decor")["passed"])
        self.assertFalse(compare_task({"kind": "table_cell", "expected": "Decor"}, "Textiles")["passed"])
        self.assertTrue(compare_task({"kind": "table_cell", "expected": None}, None)["passed"])
        self.assertFalse(compare_task({"kind": "table_cell", "expected": None}, 0)["passed"])

        set_task = {"kind": "set", "expected": ["b", "a", "c"]}
        self.assertTrue(compare_task(set_task, ["c", "a", "b"])["passed"])
        self.assertFalse(compare_task(set_task, ["a", "b"])["passed"])
        self.assertFalse(compare_task(set_task, ["a", "b", "c", "d"])["passed"])
        self.assertFalse(compare_task(set_task, "abc")["passed"])
        unhashable = compare_task(set_task, [{"a": 1}])
        self.assertFalse(unhashable["passed"])
        self.assertEqual(unhashable["reason"], "expected hashable list values")

        top = {"kind": "top_n", "expected": ["P1", "P2", "P3"]}
        self.assertTrue(compare_task(top, ["P1", "P2", "P3"])["passed"])
        partial = compare_task(top, ["P1", "PX", "P3"])
        self.assertFalse(partial["passed"])
        self.assertAlmostEqual(partial["score"], 2 / 3)
        self.assertIn("overlap=2/3", partial["reason"])
        self.assertAlmostEqual(compare_task(top, ["P3", "P2", "P1"])["score"], 1 / 3)
        self.assertEqual(compare_task(top, None)["score"], 0.0)

        unknown = compare_task({"kind": "mystery", "expected": 1}, 1)
        self.assertFalse(unknown["passed"])
        self.assertIn("unknown task kind", unknown["reason"])

    def test_extract_value_and_structured_grade_summary(self):
        structured = {
            "dq": {"customers": {"duplicate_rows": 105, "missing": 0}},
            "metrics": {
                "revenue": {
                    "annual": {"2025": {"revenue_usd": 999.0}},
                    "monthly": [
                        {"month": "2024-12", "revenue_usd": 435.0, "orders": 2},
                        {"month": "2025-01", "revenue_usd": 500.0},
                    ],
                },
                "products": {
                    "categories": [{"category": "Decor"}, {"category": "Textiles"}],
                    "top_products": [{"product_id": "P2"}, {"product_id": "P1"}],
                },
            },
        }
        tasks = [
            {"id": "dq.customers.duplicate_rows", "section": "dq", "kind": "tolerance",
             "path": ["dq", "customers", "duplicate_rows"], "expected": 100, "tolerance": 0.05},
            {"id": "metrics.revenue.annual.2025.revenue_usd", "section": "revenue",
             "kind": "numeric_exact", "path": ["metrics", "revenue", "annual", "2025", "revenue_usd"],
             "expected": 999.0},
            {"id": "metrics.revenue.monthly[2024-12].revenue_usd", "section": "revenue",
             "kind": "table_cell", "path": ["metrics", "revenue", "monthly"],
             "lookup": {"key": "month", "value": "2024-12"}, "field": "revenue_usd", "expected": 435.0},
            {"id": "metrics.revenue.monthly[2024-12].orders", "section": "revenue",
             "kind": "table_cell", "path": ["metrics", "revenue", "monthly"],
             "lookup": {"key": "month", "value": "2024-12"}, "field": "orders", "expected": 3},
            {"id": "metrics.products.categories.set", "section": "products", "kind": "set",
             "path": ["metrics", "products", "categories"], "key": "category",
             "expected": ["Decor", "Textiles"]},
            {"id": "metrics.products.top_products.top_n", "section": "products", "kind": "top_n",
             "path": ["metrics", "products", "top_products"], "key": "product_id",
             "expected": ["P1", "P2"]},
            {"id": "metrics.products.missing", "section": "products", "kind": "numeric_exact",
             "path": ["metrics", "products", "nope"], "expected": 1},
        ]
        graded = grade_structured(structured, tasks)
        results = {item["id"]: item for item in graded["results"]}
        self.assertTrue(results["dq.customers.duplicate_rows"]["passed"])
        self.assertTrue(results["metrics.revenue.annual.2025.revenue_usd"]["passed"])
        self.assertTrue(results["metrics.revenue.monthly[2024-12].revenue_usd"]["passed"])
        self.assertFalse(results["metrics.revenue.monthly[2024-12].orders"]["passed"])
        self.assertEqual(results["metrics.revenue.monthly[2024-12].orders"]["actual"], 2)
        self.assertTrue(results["metrics.products.categories.set"]["passed"])
        self.assertFalse(results["metrics.products.top_products.top_n"]["passed"])
        self.assertEqual(results["metrics.products.missing"]["reason"], "missing value")
        self.assertIsNone(results["metrics.products.missing"]["actual"])

        summary = graded["summary"]
        self.assertEqual(summary["overall"]["total"], 7)
        self.assertEqual(summary["overall"]["passed"], 4)
        self.assertAlmostEqual(summary["overall"]["score"], 4 / 7, places=5)
        self.assertEqual(summary["by_section"]["revenue"]["passed"], 2)
        self.assertEqual(summary["by_section"]["revenue"]["total"], 3)
        self.assertEqual(summary["by_kind"]["set"]["score"], 1.0)
        self.assertEqual(summary["by_kind"]["top_n"]["score"], 0.0)
        json.dumps(graded)

        self.assertEqual(
            extract_value(structured, {"kind": "table_cell", "path": ["metrics", "revenue", "monthly"],
                                       "lookup": {"key": "month", "value": "2025-01"}, "field": "orders"}),
            MISSING,
        )
        self.assertEqual(
            extract_value(structured, {"kind": "table_cell", "path": ["metrics", "revenue", "monthly"],
                                       "lookup": {"key": "month", "value": "2024-12"}, "field": "nope"}),
            MISSING,
        )

    def test_normalize_dq_maps_findings_without_inventing_missing_facts(self):
        report = {
            "version": "v1",
            "tables": [
                {"name": "customers", "rows": 10},
                {"name": "orders", "rows": 20},
                {"name": "order_items", "rows": 30},
                {"name": "support_tickets", "rows": 5},
                {"name": "products", "rows": 3},
                {"name": "fx_rates", "rows": 4},
                {"name": "marketing_spend", "rows": 6},
            ],
            "issues": [
                {"table": "customers", "issue": "duplicate_key", "column": "email",
                 "count": 2, "pct_of_rows": 20.0, "details": {"unique_values": 8}},
                {"table": "customers", "issue": "invalid_dates", "column": "signup_date",
                 "count": 1, "pct_of_rows": 10.0, "details": {}},
                {"table": "customers", "issue": "inconsistent_labels", "column": "country",
                 "count": 3, "pct_of_rows": 30.0, "details": {"raw_values": 4}},
                {"table": "customers", "issue": "inconsistent_labels", "column": "acquisition_channel",
                 "count": 2, "pct_of_rows": 20.0, "details": {"raw_values": 5}},
                {"table": "customers", "issue": "inconsistent_labels", "column": "loyalty_tier",
                 "count": 1, "pct_of_rows": 10.0, "details": {"raw_values": 3}},
                {"table": "customers", "issue": "missing_values", "column": "loyalty_tier",
                 "count": 1, "pct_of_rows": 10.0, "details": {}},
                {"table": "customers", "issue": "missing_values", "column": "age",
                 "count": 2, "pct_of_rows": 20.0, "details": {}},
                {"table": "customers", "issue": "sentinel_value", "column": "age",
                 "count": 1, "pct_of_rows": 10.0, "details": {"sentinel": 999}},
                {"table": "customers", "issue": "sentinel_value", "column": "age",
                 "count": 2, "pct_of_rows": 20.0, "details": {"sentinel": 0}},
                {"table": "orders", "issue": "duplicate_rows", "column": None,
                 "count": 2, "pct_of_rows": 10.0, "details": {}},
                {"table": "orders", "issue": "duplicate_key", "column": "order_id",
                 "count": 2, "pct_of_rows": 10.0, "details": {"unique_values": 18}},
                {"table": "orders", "issue": "invalid_dates", "column": "order_date",
                 "count": 1, "pct_of_rows": 5.0, "details": {}},
                {"table": "orders", "issue": "orphan_reference", "column": "customer_id",
                 "count": 3, "pct_of_rows": 15.0, "details": {}},
                {"table": "orders", "issue": "missing_values", "column": "currency",
                 "count": 1, "pct_of_rows": 5.0, "details": {}},
                {"table": "orders", "issue": "missing_values", "column": "shipping_fee",
                 "count": 2, "pct_of_rows": 10.0, "details": {}},
                {"table": "order_items", "issue": "nonpositive_or_missing", "column": "quantity",
                 "count": 2, "pct_of_rows": 6.7, "details": {}},
                {"table": "order_items", "issue": "nonpositive_or_missing", "column": "unit_price",
                 "count": 1, "pct_of_rows": 3.3, "details": {}},
                {"table": "order_items", "issue": "orphan_reference", "column": "product_id",
                 "count": 3, "pct_of_rows": 10.0, "details": {}},
                {"table": "order_items", "issue": "missing_values", "column": "discount_pct",
                 "count": 4, "pct_of_rows": 13.3, "details": {}},
                {"table": "support_tickets", "issue": "invalid_dates", "column": "created_at",
                 "count": 1, "pct_of_rows": 20.0, "details": {}},
                {"table": "support_tickets", "issue": "missing_values", "column": "resolution_hours",
                 "count": 2, "pct_of_rows": 40.0, "details": {}},
                {"table": "support_tickets", "issue": "missing_values", "column": "csat",
                 "count": 3, "pct_of_rows": 60.0, "details": {}},
                {"table": "products", "issue": "false_flag_rows", "column": "active",
                 "count": 1, "pct_of_rows": 33.3, "details": {}},
            ],
        }
        dq = normalize_dq(report)
        self.assertEqual(dq["customers"], {
            "rows": 10,
            "duplicate_rows": 2,
            "unique_customers": 8,
            "duplicate_share_pct": 20.0,
            "invalid_signup_dates": 1,
            "raw_country_values": 4,
            "canonical_countries": None,
            "raw_channel_values": 5,
            "canonical_channels": None,
            "raw_tier_values": 3,
            "missing_tier": 1,
            "missing_age": 2,
            "sentinel_age_999": 1,
            "sentinel_age_0": 2,
        })
        self.assertEqual(dq["orders"], {
            "rows": 20,
            "exact_duplicate_rows": 2,
            "unique_orders": 18,
            "invalid_order_dates": 1,
            "orphan_orders": 3,
            "orphan_share_pct": 15.0,
            "blank_currency": 1,
            "blank_shipping_fee": 2,
        })
        self.assertNotIn("currency_mix", dq["orders"])
        self.assertNotIn("status_mix", dq["orders"])
        self.assertEqual(dq["items"], {
            "rows": 30,
            "invalid_rows": 6,
            "nonpositive_or_blank_qty": 2,
            "zero_or_blank_price": 1,
            "unknown_product": 3,
            "blank_discount": 4,
        })
        self.assertEqual(dq["tickets"], {
            "rows": 5,
            "invalid_created_at": 1,
            "missing_resolution_hours": 2,
            "missing_csat": 3,
        })
        self.assertEqual(dq["products"], {"rows": 3, "inactive": 1})
        self.assertEqual((dq["fx_rows"], dq["spend_rows"]), (4, 6))


class BenchmarkPipelineTests(unittest.TestCase):
    def test_benchmark_structured_output_grades_with_known_dq_gaps_only(self):
        bundle = _benchmark_bundle()
        structured = bundle["structured"]
        graded = bundle["graded"]
        tasks = bundle["tasks"]
        summary = graded["summary"]

        self.assertEqual(summary["overall"], {
            "total": 587, "passed": 576, "failed": 11, "score": round(576 / 587, 6),
        })
        self.assertAlmostEqual(summary["overall"]["score"], 0.9813, places=4)
        for section in ("revenue", "channels", "retention", "products", "discounts", "support", "anomalies", "forecast"):
            self.assertEqual(summary["by_section"][section]["score"], 1.0, section)
        self.assertEqual(summary["by_section"]["dq"]["passed"], 34)
        self.assertEqual(summary["by_section"]["dq"]["total"], 45)
        for kind in ("numeric_exact", "set", "table_cell", "top_n"):
            self.assertEqual(summary["by_kind"][kind]["score"], 1.0, kind)
        self.assertEqual(summary["by_kind"]["tolerance"]["passed"], 34)
        self.assertEqual(summary["by_kind"]["tolerance"]["total"], 45)

        failed_ids = {item["id"] for item in graded["results"] if not item["passed"]}
        self.assertEqual(failed_ids, {
            "dq.customers.canonical_countries",
            "dq.customers.canonical_channels",
            "dq.orders.currency_mix.USD",
            "dq.orders.currency_mix.GBP",
            "dq.orders.currency_mix.EUR",
            "dq.orders.currency_mix.CAD",
            "dq.orders.status_mix.completed",
            "dq.orders.status_mix.returned",
            "dq.orders.status_mix.cancelled",
            "dq.orders.status_mix.refunded",
            "dq.orders.status_mix.pending",
        })
        self.assertEqual(len({task["id"] for task in tasks}), 587)

        meta = structured["meta"]
        self.assertEqual(meta["ruleset"], "harbor_hearth")
        self.assertEqual(meta["version"], "harbor_hearth@1.0.0")
        self.assertEqual(len(meta["rules_hash"]), 64)
        self.assertEqual(meta["rules_file"], "harbor_hearth.yaml")
        self.assertEqual(meta["dq_version"], "v1")
        self.assertEqual(structured["dataset"]["table_count"], 7)
        self.assertEqual(len(structured["dataset"]["hash"]), 16)
        self.assertEqual(
            [item["name"] for item in structured["dataset"]["files"]],
            ["customers.csv", "fx_rates.csv", "marketing_spend.csv", "order_items.csv",
             "orders.csv", "products.csv", "support_tickets.csv"],
        )
        self.assertEqual(structured["metrics"]["revenue"]["annual"]["2025"]["revenue_usd"], 3688134.4)
        self.assertEqual(structured["metrics"]["forecast"]["q1_2026_reference_usd"], 963690.93)
        self.assertEqual(structured["metrics"]["retention"]["churn_rate_pct"], 81.5)
        self.assertEqual(structured["dq"]["customers"]["duplicate_rows"], 826)
        self.assertEqual(structured["dq"]["orders"]["exact_duplicate_rows"], 150)
        self.assertEqual(structured["dq"]["orders"]["unique_orders"], 44026)

        # 44026 vs ground truth 43991 is 0.08%, so the +/-5% tolerance check passes.
        tolerance_result = next(
            item for item in graded["results"] if item["id"] == "dq.orders.unique_orders"
        )
        self.assertTrue(tolerance_result["passed"])
        self.assertEqual((tolerance_result["expected"], tolerance_result["actual"]), (43991, 44026))

        self.assertEqual(set(bundle["timings"]), {"parse_ms", "dq_ms", "metrics_ms", "total_ms"})
        self.assertGreater(bundle["timings"]["total_ms"], 0)
        json.dumps(graded)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="evals_runs_")
        self.out_dir = Path(self._tmp)
        self.bundle = _benchmark_bundle()
        self.structured = self.bundle["structured"]
        self.tasks = self.bundle["tasks"]
        self.timings = self.bundle["timings"]

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _run(self, **kwargs):
        params = {
            "ground_truth_path": GROUND_TRUTH,
            "expected_md_path": EXPECTED_MD,
            "data_dir": DATA_DIR,
            "out_dir": self.out_dir,
            "tasks": self.tasks,
            "pipeline_fn": lambda data_dir, ruleset: (copy.deepcopy(self.structured), dict(self.timings)),
        }
        params.update(kwargs)
        return run_eval(**params)

    def test_stores_results_compares_versions_and_flags_regressions(self):
        first = self._run(tag="baseline", model="model-a", prompt_version="prompt-a", code_version="code-a")
        self.assertNotIn("comparison", first)
        first_path = Path(first["result_path"])
        self.assertEqual(first_path, self.out_dir / f"{first['run_id']}.json")
        saved_first = json.loads(first_path.read_text(encoding="utf-8"))
        self.assertEqual(saved_first["schema_version"], 1)
        self.assertEqual(saved_first["run_id"], first["run_id"])
        self.assertEqual(saved_first["summary"]["overall"]["passed"], 576)
        self.assertEqual(saved_first["summary"]["overall"]["total"], 587)
        self.assertEqual(saved_first["versions"], {
            "prompt_version": "prompt-a",
            "model": "model-a",
            "code_version": "code-a",
            "ruleset": "harbor_hearth@1.0.0",
            "rules_hash": self.structured["meta"]["rules_hash"],
            "dq_version": "v1",
            "dataset_hash": self.structured["dataset"]["hash"],
        })
        self.assertEqual(saved_first["expectations"]["dq_tolerance_pct"], 5.0)
        self.assertEqual(saved_first["output"]["dataset"]["table_count"], 7)
        self.assertNotIn("result_path", saved_first)
        self.assertEqual(len(saved_first["results"]), 587)

        second = self._run(tag="candidate", model="model-b", prompt_version="prompt-b", code_version="code-b")
        comparison = second["comparison"]
        self.assertEqual(comparison["baseline"]["run_id"], first["run_id"])
        self.assertEqual(comparison["candidate"]["run_id"], second["run_id"])
        self.assertEqual(comparison["overall"]["delta"], 0.0)
        self.assertEqual(comparison["improved"], [])
        self.assertEqual(comparison["regressed"], [])
        self.assertTrue(comparison["versions"]["prompt_version"]["changed"])
        self.assertTrue(comparison["versions"]["model"]["changed"])
        self.assertTrue(comparison["versions"]["code_version"]["changed"])
        self.assertFalse(comparison["versions"]["rules_hash"]["changed"])
        self.assertFalse(comparison["versions"]["dataset_hash"]["changed"])
        self.assertEqual(comparison["by_section"]["revenue"]["delta"], 0.0)
        self.assertTrue((self.out_dir / f"{second['run_id']}.json").is_file())

        mutated = copy.deepcopy(self.structured)
        mutated["metrics"]["revenue"]["annual"]["2025"]["revenue_usd"] = 1.0
        mutated["metrics"]["products"]["top_products"] = mutated["metrics"]["products"]["top_products"][:-1]
        third = run_eval(
            ground_truth_path=GROUND_TRUTH,
            expected_md_path=EXPECTED_MD,
            data_dir=DATA_DIR,
            out_dir=self.out_dir,
            tag="regressed",
            model="model-c",
            prompt_version="prompt-c",
            code_version="code-c",
            tasks=self.tasks,
            pipeline_fn=lambda data_dir, ruleset: (mutated, dict(self.timings)),
        )
        third_comparison = third["comparison"]
        self.assertEqual(third_comparison["baseline"]["run_id"], second["run_id"])
        self.assertLess(third_comparison["overall"]["delta"], 0.0)
        regressed_ids = {item["id"] for item in third_comparison["regressed"]}
        self.assertIn("metrics.revenue.annual.2025.revenue_usd", regressed_ids)
        self.assertIn("metrics.products.top_products.top_n", regressed_ids)
        self.assertIn("metrics.products.top_products[P-1153].revenue_usd", regressed_ids)
        self.assertLess(third_comparison["by_section"]["revenue"]["delta"], 0.0)
        self.assertEqual(third_comparison["improved"], [])

        explicit = self._run(
            tag="explicit",
            baseline=str(first_path),
            compare_latest=False,
            save=False,
            model="model-a",
            prompt_version="prompt-a",
            code_version="code-a",
        )
        self.assertEqual(explicit["comparison"]["baseline"]["run_id"], first["run_id"])
        self.assertFalse(explicit["comparison"]["versions"]["model"]["changed"])
        self.assertNotIn("result_path", explicit)

        latest = self._run(tag="nocompare", compare_latest=False, save=False)
        self.assertNotIn("comparison", latest)

    def test_compare_runs_reports_task_set_changes(self):
        baseline = {
            "run_id": "base",
            "tag": "base",
            "versions": {"model": "a"},
            "summary": {
                "overall": {"score": 0.5, "passed": 1, "total": 2},
                "by_kind": {"tolerance": {"score": 0.5, "passed": 1, "total": 2}},
                "by_section": {"dq": {"score": 0.5, "passed": 1, "total": 2}},
            },
            "results": [
                {"id": "a", "section": "dq", "kind": "tolerance", "passed": True, "score": 1.0, "actual": 1},
                {"id": "b", "section": "dq", "kind": "tolerance", "passed": False, "score": 0.0, "actual": None},
            ],
        }
        candidate = copy.deepcopy(baseline)
        candidate["run_id"] = "cand"
        candidate["versions"]["model"] = "b"
        candidate["summary"]["overall"] = {"score": 1.0, "passed": 2, "total": 2}
        candidate["summary"]["by_kind"]["tolerance"] = {"score": 1.0, "passed": 2, "total": 2}
        candidate["summary"]["by_section"]["dq"] = {"score": 1.0, "passed": 2, "total": 2}
        candidate["results"] = [
            {"id": "a", "section": "dq", "kind": "tolerance", "passed": False, "score": 0.0, "actual": 0},
            {"id": "b", "section": "dq", "kind": "tolerance", "passed": True, "score": 1.0, "actual": 2},
            {"id": "c", "section": "dq", "kind": "set", "passed": True, "score": 1.0, "actual": []},
        ]
        comparison = compare_runs(baseline, candidate)
        self.assertEqual(comparison["overall"]["delta"], 0.5)
        self.assertEqual([item["id"] for item in comparison["improved"]], ["b"])
        self.assertEqual([item["id"] for item in comparison["regressed"]], ["a"])
        self.assertEqual(comparison["added_tasks"], ["c"])
        self.assertEqual(comparison["removed_tasks"], [])
        self.assertTrue(comparison["versions"]["model"]["changed"])

    def test_grades_existing_structured_json_without_running_pipeline(self):
        structured_path = self.out_dir / "agent.json"
        structured_path.write_text(json.dumps(self.structured), encoding="utf-8")
        called = []
        result = run_eval(
            ground_truth_path=GROUND_TRUTH,
            expected_md_path=EXPECTED_MD,
            data_dir=DATA_DIR,
            out_dir=self.out_dir,
            tag="external",
            model="external-model",
            prompt_version="external-prompt",
            tasks=self.tasks,
            structured_output=structured_path,
            pipeline_fn=lambda data_dir, ruleset: called.append(True),
            save=False,
            compare_latest=False,
        )
        self.assertEqual(called, [])
        self.assertEqual(result["summary"]["overall"]["passed"], 576)
        self.assertEqual(result["summary"]["overall"]["total"], 587)
        self.assertEqual(result["timings_ms"], {})
        self.assertEqual(result["versions"]["model"], "external-model")
        self.assertEqual(result["versions"]["prompt_version"], "external-prompt")

    def test_cli_forwards_flags_and_prints_summary(self):
        args = build_parser().parse_args([
            "--tag", "cli", "--model", "m", "--prompt-version", "p", "--code-version", "c",
            "--compare", "base", "--no-compare", "--langsmith", "--json", "--structured", "agent.json",
        ])
        self.assertEqual((args.tag, args.model, args.prompt_version, args.code_version), ("cli", "m", "p", "c"))
        self.assertEqual(args.compare, "base")
        self.assertEqual(args.structured, "agent.json")
        self.assertTrue(args.no_compare)
        self.assertTrue(args.langsmith)
        self.assertTrue(args.json)

        fake_result = {
            "run_id": "run-1",
            "summary": {
                "overall": {"score": 1.0, "passed": 2, "total": 2},
                "by_section": {"dq": {"score": 1.0, "passed": 2, "total": 2}},
                "by_kind": {"tolerance": {"score": 1.0, "passed": 2, "total": 2}},
            },
            "comparison": {
                "baseline": {"run_id": "run-0"},
                "overall": {"delta": 0.25},
                "regressed": [],
                "improved": [{"id": "x"}],
            },
            "langsmith": {"status": "skipped"},
            "result_path": "C:/tmp/run-1.json",
        }
        buffer = io.StringIO()
        with patch("evals.runner.run_eval", return_value=fake_result) as mocked:
            with redirect_stdout(buffer):
                code = main(["--tag", "cli", "--out-dir", str(self.out_dir), "--no-compare"])
        self.assertEqual(code, 0)
        kwargs = mocked.call_args.kwargs
        self.assertEqual(kwargs["tag"], "cli")
        self.assertEqual(kwargs["out_dir"], str(self.out_dir))
        self.assertFalse(kwargs["compare_latest"])
        self.assertTrue(kwargs["save"])
        output = buffer.getvalue()
        self.assertIn("run_id: run-1", output)
        self.assertIn("score: 1.0000 (2/2 passed)", output)
        self.assertIn("comparison vs run-0", output)
        self.assertIn("stored: C:/tmp/run-1.json", output)


class _FakeExample:
    def __init__(self, metadata):
        self.metadata = metadata


class _FakeClient:
    def __init__(self):
        self.datasets = set()
        self.examples = {}
        self.deleted = []

    def has_dataset(self, *, dataset_name=None, dataset_id=None):
        return dataset_name in self.datasets

    def create_dataset(self, dataset_name, *, description=None, metadata=None):
        self.datasets.add(dataset_name)
        self.examples.setdefault(dataset_name, [])
        return SimpleNamespace(name=dataset_name)

    def list_examples(self, *, dataset_name=None, **kwargs):
        return [_FakeExample(item.get("metadata") or {}) for item in self.examples.get(dataset_name, [])]

    def create_examples(self, *, dataset_name=None, examples=None, **kwargs):
        self.examples.setdefault(dataset_name, []).extend(examples or [])
        return {"count": len(examples or [])}

    def delete_dataset(self, *, dataset_name=None, dataset_id=None):
        self.deleted.append(dataset_name)
        self.datasets.discard(dataset_name)
        self.examples.pop(dataset_name, None)


class LangSmithWiringTests(unittest.TestCase):
    def setUp(self):
        self.tasks = [
            {"id": "m.a", "section": "revenue", "kind": "numeric_exact",
             "path": ["metrics", "revenue", "a"], "expected": 10.0, "source": "ground_truth.json"},
            {"id": "m.b", "section": "revenue", "kind": "tolerance",
             "path": ["metrics", "revenue", "b"], "expected": 100, "tolerance": 0.05,
             "source": "ground_truth.json+EXPECTED_ANALYSIS.md"},
            {"id": "m.c", "section": "products", "kind": "set",
             "path": ["metrics", "products", "categories"], "key": "category",
             "expected": ["Decor", "Textiles"], "source": "ground_truth.json"},
            {"id": "m.d", "section": "products", "kind": "top_n",
             "path": ["metrics", "products", "top_products"], "key": "product_id",
             "expected": ["P1", "P2"], "top_n": 2, "source": "ground_truth.json+EXPECTED_ANALYSIS.md"},
            {"id": "m.e", "section": "revenue", "kind": "table_cell",
             "path": ["metrics", "revenue", "monthly"], "lookup": {"key": "month", "value": "2024-01"},
             "field": "revenue_usd", "expected": 50.0, "source": "ground_truth.json"},
        ]
        self.structured = {
            "metrics": {
                "revenue": {"a": 10.0, "b": 104, "monthly": [{"month": "2024-01", "revenue_usd": 50.0}]},
                "products": {
                    "categories": [{"category": "Textiles"}, {"category": "Decor"}],
                    "top_products": [{"product_id": "P1"}, {"product_id": "P2"}],
                },
            }
        }

    def test_sync_dataset_is_idempotent_and_recreates_on_spec_change(self):
        client = _FakeClient()
        first = langsmith_sync.sync_dataset(self.tasks, "hh-evals", client)
        self.assertEqual(first, {
            "dataset": "hh-evals", "created": True, "recreated": False, "uploaded": 5, "total": 5,
        })
        self.assertEqual(len(client.examples["hh-evals"]), 5)
        example = client.examples["hh-evals"][0]
        self.assertEqual(example["inputs"], {
            "task_id": "m.a", "kind": "numeric_exact", "path": ["metrics", "revenue", "a"], "section": "revenue",
        })
        self.assertEqual(example["outputs"], {"task_id": "m.a", "kind": "numeric_exact", "expected": 10.0})
        self.assertEqual(example["metadata"]["task_id"], "m.a")
        self.assertEqual(len(example["metadata"]["spec_hash"]), 16)
        cell_example = client.examples["hh-evals"][4]
        self.assertEqual(cell_example["inputs"]["lookup"], {"key": "month", "value": "2024-01"})
        self.assertEqual(cell_example["inputs"]["field"], "revenue_usd")
        self.assertEqual(cell_example["outputs"]["kind"], "table_cell")

        second = langsmith_sync.sync_dataset(self.tasks, "hh-evals", client)
        self.assertEqual(second, {
            "dataset": "hh-evals", "created": False, "recreated": False, "uploaded": 0, "total": 5,
        })
        self.assertEqual(client.deleted, [])

        changed = copy.deepcopy(self.tasks)
        changed[0]["expected"] = 11.0
        third = langsmith_sync.sync_dataset(changed, "hh-evals", client)
        self.assertEqual(third, {
            "dataset": "hh-evals", "created": True, "recreated": True, "uploaded": 5, "total": 5,
        })
        self.assertEqual(client.deleted, ["hh-evals"])
        self.assertEqual(client.examples["hh-evals"][0]["outputs"]["expected"], 11.0)
        self.assertEqual(len(client.examples["hh-evals"]), 5)

        missing = langsmith_sync.sync_dataset(self.tasks[:2], "hh-evals", client)
        self.assertTrue(missing["recreated"])
        self.assertEqual(client.examples["hh-evals"][0]["outputs"]["expected"], 10.0)

    def test_experiment_target_and_evaluator_reuse_grader_logic(self):
        client = _FakeClient()
        captured = {}

        def fake_evaluate(target, **kwargs):
            captured["target"] = target
            captured.update(kwargs)
            return SimpleNamespace(experiment_name="exp-1", experiment_id="123")

        info = langsmith_sync.run_experiment(
            self.structured,
            self.tasks,
            "hh-evals",
            "exp-prefix",
            metadata={"model": "m1"},
            client=client,
            evaluate_fn=fake_evaluate,
        )
        self.assertEqual(info, {
            "dataset": "hh-evals", "experiment_prefix": "exp-prefix",
            "experiment_name": "exp-1", "experiment_id": "123",
        })
        self.assertEqual(captured["data"], "hh-evals")
        self.assertEqual(captured["experiment_prefix"], "exp-prefix")
        self.assertEqual(captured["metadata"], {"model": "m1"})
        self.assertIs(captured["client"], client)

        target = captured["target"]
        evaluator = captured["evaluators"][0]
        task_by_id = {task["id"]: task for task in self.tasks}
        example = SimpleNamespace(outputs=task_by_id["m.a"])
        output = target({"task_id": "m.a", "kind": "numeric_exact", "path": ["metrics", "revenue", "a"]})
        self.assertEqual(output, {"found": True, "value": 10.0})
        result = evaluator(SimpleNamespace(outputs=output), example)
        self.assertEqual(result, {"key": "numeric_exact", "score": 1.0, "comment": "ok"})

        bad = evaluator(SimpleNamespace(outputs={"found": True, "value": 9.0}), example)
        self.assertEqual(bad["score"], 0.0)
        self.assertIn("expected 10.0", bad["comment"])

        missing_input = {"task_id": "m.missing", "kind": "numeric_exact",
                         "path": ["metrics", "revenue", "missing"]}
        missing_output = target(missing_input)
        self.assertEqual(missing_output, {"found": False, "value": None})
        missing_result = evaluator(
            SimpleNamespace(outputs=missing_output),
            SimpleNamespace(outputs={"task_id": "m.missing", "kind": "numeric_exact", "expected": 1.0}),
        )
        self.assertEqual(missing_result["score"], 0.0)
        self.assertEqual(missing_result["comment"], "missing value")

        cell_input = {"task_id": "m.e", "kind": "table_cell", "path": ["metrics", "revenue", "monthly"],
                      "lookup": {"key": "month", "value": "2024-01"}, "field": "revenue_usd"}
        self.assertEqual(target(cell_input), {"found": True, "value": 50.0})
        set_input = {"task_id": "m.c", "kind": "set", "path": ["metrics", "products", "categories"],
                     "key": "category"}
        self.assertEqual(target(set_input), {"found": True, "value": ["Textiles", "Decor"]})

    def test_run_langsmith_skips_without_key_and_wires_through_runner(self):
        with patch.object(langsmith_sync, "get_client", return_value=None):
            skipped = langsmith_sync.run_langsmith(
                self.structured, self.tasks, dataset_name="hh", experiment_prefix="exp",
            )
        self.assertEqual(skipped["status"], "skipped")

        client = _FakeClient()
        captured = {}

        def fake_evaluate(target, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(experiment_name="exp-2")

        bundle = _benchmark_bundle()
        result = run_eval(
            ground_truth_path=GROUND_TRUTH,
            expected_md_path=EXPECTED_MD,
            data_dir=DATA_DIR,
            tag="ls",
            save=False,
            compare_latest=False,
            tasks=bundle["tasks"],
            pipeline_fn=lambda data_dir, ruleset: (bundle["structured"], dict(bundle["timings"])),
            langsmith=True,
            langsmith_dataset="hh-runner",
            experiment_prefix="hh-prefix",
            langsmith_client=client,
            evaluate_fn=fake_evaluate,
        )
        self.assertNotIn("result_path", result)
        self.assertEqual(result["langsmith"]["status"], "ok")
        self.assertEqual(result["langsmith"]["sync"], {
            "dataset": "hh-runner", "created": True, "recreated": False,
            "uploaded": 587, "total": 587,
        })
        self.assertEqual(result["langsmith"]["experiment"]["experiment_name"], "exp-2")
        self.assertEqual(captured["data"], "hh-runner")
        self.assertEqual(captured["experiment_prefix"], "hh-prefix")
        self.assertEqual(captured["metadata"]["run_id"], result["run_id"])
        self.assertEqual(captured["metadata"]["ruleset"], "harbor_hearth@1.0.0")
        self.assertEqual(len(client.examples["hh-runner"]), 587)

    def test_langsmith_error_does_not_discard_local_result(self):
        client = _FakeClient()

        def broken_evaluate(target, **kwargs):
            raise RuntimeError("langsmith offline")

        bundle = _benchmark_bundle()
        result = run_eval(
            ground_truth_path=GROUND_TRUTH,
            expected_md_path=EXPECTED_MD,
            data_dir=DATA_DIR,
            tag="ls-error",
            save=False,
            compare_latest=False,
            tasks=bundle["tasks"],
            pipeline_fn=lambda data_dir, ruleset: (bundle["structured"], dict(bundle["timings"])),
            langsmith=True,
            langsmith_dataset="hh-broken",
            langsmith_client=client,
            evaluate_fn=broken_evaluate,
        )
        self.assertEqual(result["summary"]["overall"]["passed"], 576)
        self.assertEqual(result["langsmith"]["status"], "error")
        self.assertIn("langsmith offline", result["langsmith"]["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
