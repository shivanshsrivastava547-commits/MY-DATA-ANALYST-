"""Self-eval tests for the declarative business-rules / metric layer.

Run from backend/:
    .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""

import asyncio
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

import httpx
import pandas as pd
from fastapi import FastAPI

from app.core import job_manager_file as jm
from app.core import metric_engine
from app.core.metric_engine import compute_metrics, load_ruleset, unwrap_metrics
from app.core.multi_table import build_job_data
from app.core.security import TokenData, get_current_user
from app.routers import metrics as metrics_router

BENCHMARK_DIR = Path(__file__).resolve().parents[2] / "benchmark_harbor_hearth" / "data"
GROUND_TRUTH = Path(__file__).resolve().parents[2] / "benchmark_harbor_hearth" / "ground_truth.json"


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
    """Small 7-table dataset exercising every declarative rule."""
    customers = pd.DataFrame([
        ["C1", "a@x.com", "2024-01-10", "US", "Google Ads", "Gold"],
        ["C1DUP", " A@X.COM ", "2024-02-01", "US", "Google Ads", "Gold"],
        ["C1BAD", "a@x.com", "bad", "US", "Google Ads", "Gold"],
        ["C2", "b@x.com", "2024-02-15", "UK", "Meta", "Silver"],
        ["C3", "c@x.com", "2024-03-20", "DE", "TikTok", None],
        ["C4", "d@x.com", "2024-07-01", "US", "Organic", "Gold"],
        ["C5", "e@x.com", "2024-08-01", "US", "Meta", "Gold"],
        ["C6", "f@x.com", "2025-01-05", "US", "Meta", "Gold"],
        ["C7", "g@x.com", "2023-05-01", "US", "Google Ads", "Bronze"],
    ], columns=["customer_id", "email", "signup_date", "country", "acquisition_channel", "loyalty_tier"])

    orders = pd.DataFrame([
        ["O1", "C1DUP", "2024-01-15", "completed", "eur", 10.0, " save10 "],
        ["O1", "C1DUP", "2024-01-15", "completed", "eur", 10.0, " save10 "],
        ["O2", "C2", "2024-02-20", "completed", "USD", 5.0, "N/A"],
        ["O2", "C2", "2024-02-20", "completed", "USD", 5.0, "N/A"],
        ["O3", "C3", "2024-03-05", "completed", "USD", 0.0, "NONE"],
        ["O4", "C4", "2024-07-10", "completed", "USD", 0.0, ""],
        ["O5", "C4", "2025-07-10", "completed", "USD", 0.0, None],
        ["O6", "C5", "2024-08-05", "completed", "USD", 0.0, ""],
        ["O6b", "C5", "2024-09-05", "completed", "USD", 10.0, ""],
        ["O7", "C1", "2024-06-01", "returned", "USD", 5.0, ""],
        ["O8", "C2", "2024-06-02", "refunded", "USD", 0.0, ""],
        ["O9", "C3", "2024-06-03", "cancelled", "USD", 0.0, ""],
        ["O10", "C4", "2024-06-04", "pending", "USD", 0.0, ""],
        ["O11", "C-ORPHAN", "2025-01-10", "completed", "USD", 0.0, ""],
        ["O12", "C6", "2025-02-10", "completed", "USD", 0.0, ""],
        ["O13", "C7", "2023-11-10", "completed", "USD", 0.0, ""],
        ["O14", "C6", "2025-02-30", "completed", "USD", 0.0, ""],
        ["O15", "C3", "2025-08-01", "completed", "USD", 0.0, ""],
        ["O16", "C2", "2024-02-25", "completed", "", 0.0, ""],
        ["O17", "C1", "2024-07-15", "completed", "USD", 0.0, ""],
        ["O18", "C2", "2024-11-11", "completed", "USD", 0.0, ""],
        ["O19", "C4", "2025-11-11", "completed", "USD", 0.0, ""],
        ["O20", "C4", "2025-12-11", "completed", "USD", 0.0, ""],
    ], columns=["order_id", "customer_id", "order_date", "status", "currency", "shipping_fee", "promo_code"])

    order_items = pd.DataFrame([
        ["O1", "P1", 2, 100.0, 10.0],
        ["O1", "P2", 1, 50.0, None],
        ["O2", "P1", 20, 10.0, 0.0],
        ["O3", "P2", 1, 50.0, 20.0],
        ["O4", "P1", 1, 100.0, 0.0],
        ["O5", "P1", 2, 100.0, 0.0],
        ["O6", "P2", 1, 80.0, 30.0],
        ["O6b", "P1", 1, 40.0, 0.0],
        ["O7", "P1", 1, 100.0, 0.0],
        ["O8", "P2", 2, 30.0, 0.0],
        ["O9", "P1", 1, 100.0, 0.0],
        ["O10", "P1", 1, 100.0, 0.0],
        ["O11", "P1", 5, 20.0, 0.0],
        ["O12", "P3", 1, 120.0, 0.0],
        ["O13", "P1", 1, 100.0, 0.0],
        ["O14", "P1", 1, 100.0, 0.0],
        ["O15", "P1", 1, 100.0, 0.0],
        ["O16", "P2", 1, 10.0, 0.0],
        ["O17", "P1", 1, 10.0, 0.0],
        ["O18", "P1", 1, 100.0, 0.0],
        ["O19", "P1", 1, 100.0, 0.0],
        ["O20", "P1", 1, 100.0, 0.0],
        ["O1", "P1", 0, 100.0, 0.0],
        ["O1", "P1", 1, 0.0, 0.0],
        ["O1", "P999", 1, 10.0, 0.0],
        ["O1", "P1", 1, 100.0, 150.0],
        ["O4", "P1", 1, 100.0, -5.0],
    ], columns=["order_id", "product_id", "quantity", "unit_price", "discount_pct"])

    products = pd.DataFrame([
        ["P1", "Lamp", "Lighting", 40.0, "2022-01-01"],
        ["P2", "Chair", "Furniture", 30.0, "2023-05-01"],
        ["P3", "New Lamp", "Lighting", 50.0, "2025-01-15"],
    ], columns=["product_id", "product_name", "category", "unit_cost", "launch_date"])

    fx_rows = [
        ["2023-11", "USD", 1.0],
        ["2024-01", "USD", 1.0], ["2024-01", "EUR", 1.2],
        ["2024-02", "USD", 1.0], ["2024-03", "USD", 1.0], ["2024-06", "USD", 1.0],
        ["2024-07", "USD", 1.0], ["2024-08", "USD", 1.0], ["2024-09", "USD", 1.0],
        ["2024-11", "USD", 1.0], ["2025-01", "USD", 1.0], ["2025-02", "USD", 1.0],
        ["2025-07", "USD", 1.0], ["2025-08", "USD", 1.0], ["2025-11", "USD", 1.0],
        ["2025-12", "USD", 1.0],
    ]
    fx_rates = pd.DataFrame(fx_rows, columns=["month", "currency", "rate_to_usd"])

    spend_rows = [
        ["2023-06", "Google Ads", 100.0],
        ["2024-01", "Google Ads", 120.0], ["2024-01", "Meta", 20.0],
        ["2024-03", "TikTok", 60.0],
        ["2024-07", "Google Ads", 80.0], ["2024-08", "Meta", 40.0],
        ["2025-01", "Google Ads", 150.0], ["2025-03", "Meta", 250.0],
        *[[f"2025-{month:02d}", "TikTok", 100.0] for month in range(5, 11)],
        ["2025-11", "TikTok", 700.0],
    ]
    marketing_spend = pd.DataFrame(spend_rows, columns=["month", "channel", "spend_usd"])

    support_tickets = pd.DataFrame([
        ["T1", "2024-02-01 10:00:00", "Late Delivery", "High", "Resolved", 10.0, 20.0, 5, "O2"],
        ["T2", "2024-02-10 09:00:00", "broken in transit", "Low", "Open", 50.0, None, None, "O2"],
        ["T3", "not-a-date", "other", "High", "Open", 5.0, 5.0, 4, "O3"],
        ["T4", "2025-12-30 00:00:00", "general enquiry", "Urgent", "Open", 2.0, 100.0, 4, "O12"],
    ], columns=[
        "ticket_id", "created_at", "issue_type", "priority", "status",
        "first_response_hours", "resolution_hours", "csat", "order_id",
    ])

    return {
        "customers": customers,
        "orders": orders,
        "order_items": order_items,
        "products": products,
        "fx_rates": fx_rates,
        "marketing_spend": marketing_spend,
        "support_tickets": support_tickets,
    }


def _walk_trace(node, path=""):
    """Yield (path, leaf) for trace leaves and (path, value) for bare numerics."""
    if isinstance(node, dict):
        if set(node.keys()) == {"value", "rule", "query", "version"}:
            yield path, node
            return
        for key, value in node.items():
            yield from _walk_trace(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _walk_trace(value, f"{path}[{index}]")
    elif isinstance(node, (int, float)) and not isinstance(node, bool):
        yield path, node


def _by_key(items, key):
    return {item[key]: item for item in items}


class MetricEngineSyntheticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tables = _synthetic_tables()
        cls.report = compute_metrics(cls.tables)
        cls.values = cls.report["values"]

    def test_cleaning_status_fx_formula_and_traceability(self):
        report = self.report
        values = self.values
        self.assertEqual(report["ruleset"], "harbor_hearth")
        self.assertEqual(report["version"], "harbor_hearth@1.0.0")
        self.assertEqual(len(report["rules_hash"]), 64)
        self.assertEqual(report["rules_file"], "harbor_hearth.yaml")

        revenue = values["revenue"]
        self.assertEqual(len(revenue["monthly"]), 36)
        monthly = _by_key(revenue["monthly"], "month")
        # Exact duplicate order O1 was dropped; EUR converted at the Jan-2024 rate 1.2;
        # shipping converted too; blank discount treated as 0.
        self.assertEqual(monthly["2024-01"]["revenue_usd"], 288.0)
        self.assertEqual(monthly["2024-01"]["orders"], 1)
        self.assertEqual(monthly["2024-02"]["revenue_usd"], 215.0)
        self.assertEqual(monthly["2024-02"]["orders"], 2)
        self.assertEqual(revenue["annual"]["2023"]["revenue_usd"], 100.0)
        self.assertEqual(revenue["annual"]["2024"]["revenue_usd"], 859.0)
        self.assertEqual(revenue["annual"]["2025"]["revenue_usd"], 720.0)
        self.assertEqual(revenue["annual"]["yoy_2025_pct"], -16.2)
        self.assertEqual(revenue["halves"]["2024_H1"], 543.0)
        self.assertEqual(revenue["halves"]["2025_H2"], 500.0)
        self.assertEqual(revenue["halves"]["h1_2025_vs_h1_2024_pct"], -59.5)
        self.assertEqual(revenue["halves"]["h2_2025_vs_h2_2024_pct"], 58.2)
        self.assertEqual(revenue["halves"]["q4_share_2025_pct"], 27.8)

        # Statuses: returned/refunded earn zero revenue but count as returns; cancelled/pending excluded.
        self.assertEqual(revenue["completed_orders"], 16)
        self.assertEqual(revenue["aov_usd"], 104.94)
        self.assertEqual(revenue["returned_orders"], 1)
        self.assertEqual(revenue["refunded_orders"], 1)
        self.assertEqual(revenue["cancelled_orders"], 1)
        self.assertEqual(revenue["pending_orders"], 1)
        self.assertEqual(revenue["return_refund_rate_pct"], 11.1)

        # Bulk threshold 20 units: only O2 (20 units) qualifies.
        self.assertEqual(revenue["bulk_orders"], 1)
        self.assertEqual(revenue["bulk_revenue_usd"], 205.0)
        self.assertEqual(revenue["bulk_revenue_share_pct"], 12.2)
        self.assertEqual(revenue["bulk_avg_order_value"], 205.0)
        self.assertEqual([row["month"] for row in revenue["top_months"]], ["2024-01", "2024-02", "2025-07"])

        # Provenance on every numeric leaf.
        trace = report["metrics"]["revenue"]["annual"]["2024"]["revenue_usd"]
        self.assertEqual(trace["value"], 859.0)
        self.assertEqual(trace["rule"], "revenue.item_net_formula")
        self.assertIn("2024", trace["query"])
        self.assertEqual(trace["version"], "harbor_hearth@1.0.0")

        leaves = list(_walk_trace(report["metrics"]))
        traced = [node for _, node in leaves if isinstance(node, dict)]
        bare = [path for path, node in leaves if not isinstance(node, dict)]
        self.assertEqual(bare, [])
        self.assertGreater(len(traced), 250)
        for node in traced:
            self.assertTrue(node["rule"])
            self.assertTrue(node["query"])
            self.assertEqual(node["version"], "harbor_hearth@1.0.0")
        self.assertEqual(unwrap_metrics(report["metrics"]), values)

    def test_channels_cohort_ltv_payback_and_churn(self):
        values = self.values
        channels = values["channels"]
        rows_2024 = _by_key(channels["annual"]["2024"]["rows"], "channel")
        self.assertEqual(rows_2024["Google Ads"]["spend_usd"], 200.0)
        self.assertEqual(rows_2024["Google Ads"]["new_customers"], 1)
        self.assertEqual(rows_2024["Google Ads"]["cac_usd"], 200.0)
        self.assertEqual(rows_2024["Meta"]["spend_usd"], 60.0)
        self.assertEqual(rows_2024["Meta"]["new_customers"], 2)
        self.assertEqual(rows_2024["Meta"]["cac_usd"], 30.0)
        self.assertEqual(rows_2024["Organic"]["cac_usd"], None)
        self.assertEqual(channels["annual"]["2024"]["total_new_customers"], 5)
        self.assertEqual(channels["annual"]["2024"]["total_spend_usd"], 320.0)
        self.assertEqual(channels["annual"]["2024"]["blended_cac_usd"], 64.0)
        self.assertEqual(channels["annual"]["2024"]["paid_cac_usd"], 80.0)
        self.assertEqual(rows_2024["TikTok"]["cac_usd"], 60.0)
        rows_2023 = _by_key(channels["annual"]["2023"]["rows"], "channel")
        self.assertEqual(rows_2023["Google Ads"]["cac_usd"], 100.0)
        rows_2025 = _by_key(channels["annual"]["2025"]["rows"], "channel")
        self.assertEqual(rows_2025["Meta"]["new_customers"], 1)
        self.assertEqual(rows_2025["Meta"]["cac_usd"], 250.0)
        self.assertEqual(channels["annual"]["2025"]["total_spend_usd"], 1700.0)

        cohort = _by_key(channels["cohort_2024"], "channel")
        self.assertEqual(cohort["Google Ads"]["ltv12_usd"], 298.0)
        self.assertEqual(cohort["Google Ads"]["ltv_cac_ratio"], 1.49)
        self.assertEqual(cohort["Google Ads"]["payback_month"], None)
        self.assertEqual(cohort["Meta"]["ltv12_usd"], 210.5)
        self.assertEqual(cohort["Meta"]["ltv_cac_ratio"], 7.02)
        self.assertEqual(cohort["Meta"]["payback_month"], 1)
        self.assertEqual(cohort["TikTok"]["ltv12_usd"], 40.0)
        self.assertEqual(cohort["TikTok"]["ltv_cac_ratio"], 0.67)
        self.assertEqual(cohort["TikTok"]["payback_month"], None)
        self.assertEqual(cohort["Organic"]["ltv12_usd"], 300.0)
        self.assertEqual(cohort["Organic"]["ltv_cac_ratio"], None)
        self.assertEqual(cohort["Email"]["ltv12_usd"], 0.0)

        retention = values["retention"]
        overall = retention["overall_2024"]
        self.assertEqual(overall["cohort_size"], 5)
        self.assertEqual(overall["M1"], 20.0)
        self.assertEqual(overall["M3"], 0.0)
        self.assertEqual(overall["M6"], 20.0)
        self.assertEqual(overall["M12"], 20.0)
        quarterly = {row["cohort"]: row for row in retention["quarterly_cohorts"]}
        self.assertEqual(quarterly["2024-Q1"]["size"], 3)
        self.assertEqual(quarterly["2024-Q1"]["M6"], 33.3)
        self.assertEqual(quarterly["2024-Q2"]["M1"], None)
        self.assertEqual(quarterly["2024-Q3"]["M1"], 50.0)
        self.assertEqual(quarterly["2024-Q3"]["M12"], 50.0)
        self.assertEqual(retention["repeat_rate_12m_pct"], 80.0)
        self.assertEqual(retention["churn_rate_pct"], 60.0)
        self.assertEqual(retention["churn_cohort_size"], 5)
        churn = _by_key(retention["churn_by_channel"], "channel")
        self.assertEqual((churn["Meta"]["customers"], churn["Meta"]["churn_pct"]), (2, 100.0))
        self.assertEqual((churn["TikTok"]["customers"], churn["TikTok"]["churn_pct"]), (1, 0.0))
        self.assertEqual((churn["Organic"]["customers"], churn["Organic"]["churn_pct"]), (1, 0.0))

    def test_products_discounts_and_promotions(self):
        values = self.values
        products = values["products"]
        categories = _by_key(products["categories"], "category")
        lighting = categories["Lighting"]
        self.assertEqual(
            (lighting["revenue_usd"], lighting["units_sold"], lighting["gross_margin_pct"]),
            (1486.0, 38, -4.0),
        )
        self.assertEqual(
            (lighting["return_rate_pct"], lighting["revenue_share_pct"], lighting["tickets_per_1k_orders"]),
            (7.1, 90.0, 187.5),
        )
        furniture = categories["Furniture"]
        self.assertEqual(
            (furniture["revenue_usd"], furniture["units_sold"], furniture["gross_margin_pct"]),
            (166.0, 4, 24.1),
        )
        self.assertEqual(
            (furniture["return_rate_pct"], furniture["revenue_share_pct"], furniture["tickets_per_1k_orders"]),
            (20.0, 10.0, 200.0),
        )
        self.assertEqual([row["product_id"] for row in products["top_products"]], ["P1", "P2", "P3"])
        self.assertEqual(products["top_products"][0]["revenue_usd"], 1366.0)
        self.assertEqual(products["top_products"][0]["margin_pct"], -9.5)
        self.assertEqual(products["new_2025_launch_revenue_share_pct"], 16.7)
        self.assertEqual(
            products["lighting_vs_others"],
            {
                "lighting_return_rate_pct": 7.1,
                "other_categories_avg_return_rate_pct": 20.0,
                "lighting_tickets_per_1k_orders": 187.5,
                "other_categories_avg_tickets_per_1k_orders": 200.0,
                "lighting_margin_pct": -4.0,
            },
        )

        discounts = values["discounts"]
        self.assertEqual(discounts["completed_items"], 17)
        self.assertEqual(discounts["discounted_item_share_pct"], 17.6)
        self.assertEqual(discounts["effective_discount_pct"], 3.4)
        self.assertEqual(discounts["discounted_revenue_share_pct"], 18.9)
        buckets = _by_key(discounts["buckets"], "bucket")
        self.assertEqual(
            (buckets["0%"]["items"], buckets["0%"]["revenue_usd"], buckets["0%"]["revenue_share_pct"]),
            (14, 1340.0, 81.1),
        )
        self.assertEqual(buckets["0%"]["gross_margin_pct"], -13.1)
        self.assertEqual(
            (buckets["1-15%"]["items"], buckets["1-15%"]["revenue_usd"], buckets["1-15%"]["gross_margin_pct"]),
            (1, 216.0, 55.6),
        )
        self.assertEqual(
            (buckets["16-30%"]["items"], buckets["16-30%"]["revenue_usd"], buckets["16-30%"]["gross_margin_pct"]),
            (2, 96.0, 37.5),
        )
        self.assertEqual(
            (buckets["31-50%"]["items"], buckets["31-50%"]["revenue_usd"], buckets["31-50%"]["gross_margin_pct"]),
            (0, 0.0, 0.0),
        )
        self.assertEqual(
            (buckets[">50%"]["items"], buckets[">50%"]["revenue_usd"], buckets[">50%"]["gross_margin_pct"]),
            (0, 0.0, 0.0),
        )
        # Promo normalization: SAVE10 only; N/A, NONE, blanks are non-promo.
        self.assertEqual(discounts["promo_order_share_pct"], 6.7)
        self.assertEqual(discounts["promo_orders_aov_usd"], 288.0)
        self.assertEqual(discounts["nonpromo_orders_aov_usd"], 84.71)
        self.assertEqual(discounts["promo_margin_pct"], 52.2)
        self.assertEqual(discounts["nonpromo_margin_pct"], 37.1)
        self.assertEqual(discounts["top_promo_codes"], [{"code": "SAVE10", "orders": 1}])
        self.assertIn("excluding bulk", discounts["promo_aov_basis"])

    def test_support_anomalies_and_forecast(self):
        values = self.values
        support = values["support"]
        self.assertEqual((support["tickets"], support["valid_created_at"]), (4, 3))
        self.assertEqual(support["tickets_per_1k_orders"], 200.0)
        self.assertEqual(support["tickets_per_1k_2024"], 153.8)
        self.assertEqual(support["tickets_per_1k_2025"], 166.7)
        issues = _by_key(support["issue_mix"], "issue")
        self.assertEqual(issues["Delivery delay"]["count"], 1)
        self.assertEqual(issues["Damaged item"]["count"], 1)
        self.assertEqual(issues["Other"]["count"], 1)
        self.assertEqual(issues["Delivery delay"]["share_pct"], 25.0)
        self.assertEqual(support["priority_mix"], {"High": 33.3, "Low": 33.3, "Urgent": 33.3})
        self.assertEqual(support["sla_breach_rate_pct"], 66.7)
        self.assertEqual(support["avg_first_response_h"], 20.7)
        self.assertEqual(support["avg_resolution_h"], 60.0)
        self.assertEqual(support["csat_avg"], 4.5)
        self.assertEqual(support["csat_response_rate_pct"], 66.7)
        self.assertEqual(support["open_ticket_share_pct"], 66.7)

        anomalies = values["anomalies"]
        self.assertEqual(anomalies["tiktok_nov_2025_spend_usd"], 700.0)
        self.assertEqual(anomalies["tiktok_may_oct_2025_median_usd"], 100.0)
        self.assertEqual(anomalies["tiktok_nov_ratio_vs_median"], 7.0)
        self.assertEqual(anomalies["tiktok_2025_total_spend_usd"], 1300.0)
        self.assertEqual(anomalies["tiktok_2025_excess_if_nov_normal"], 600.0)
        self.assertEqual(anomalies["tiktok_share_of_2025_spend_pct"], 76.5)
        self.assertEqual(anomalies["bulk_orders_completed"], 1)
        self.assertEqual(anomalies["bulk_revenue_usd"], 205.0)
        self.assertEqual(anomalies["bulk_revenue_share_pct"], 12.2)
        self.assertEqual(anomalies["bulk_aov_usd"], 205.0)
        self.assertEqual(anomalies["nonbulk_aov_usd"], 98.27)
        self.assertEqual(anomalies["return_refund_rate_by_year_pct"], {"2023": 0.0, "2024": 18.2, "2025": 0.0})
        self.assertEqual(anomalies["adjusted_2025_spend_ex_anomaly_usd"], 1100.0)
        self.assertEqual(anomalies["adjusted_2025_blended_cac_usd"], 1100.0)
        self.assertEqual(anomalies["tiktok_adjusted_2025_spend_usd"], 700.0)
        self.assertEqual(anomalies["tiktok_adjusted_2025_cac_usd"], 0.0)
        self.assertEqual(anomalies["spend_growth_2025_reported_pct"], 431.2)
        self.assertEqual(anomalies["spend_growth_2025_ex_anomaly_pct"], 243.8)
        efficiency = anomalies["marketing_efficiency"]
        self.assertEqual(efficiency["2024"]["spend_usd"], 320.0)
        self.assertEqual(efficiency["2024"]["spend_pct_of_revenue"], 37.3)
        self.assertEqual(efficiency["2024"]["revenue_per_spend_dollar"], 2.68)
        self.assertEqual(efficiency["2025"]["spend_pct_of_revenue"], 236.1)
        self.assertEqual(efficiency["2025"]["revenue_per_spend_dollar"], 0.42)
        self.assertEqual(efficiency["h2_spend_2024_usd"], 120.0)
        self.assertEqual(efficiency["h2_spend_2025_usd"], 1100.0)
        self.assertEqual(efficiency["h2_spend_growth_2025_vs_2024_pct"], 816.7)
        self.assertEqual(efficiency["h2_revenue_growth_2025_vs_2024_pct"], 58.2)

        forecast = values["forecast"]
        self.assertEqual(forecast["q1_2025_actual_usd"], 220.0)
        self.assertEqual(forecast["q4_2024_actual_usd"], 100.0)
        self.assertEqual(forecast["q4_2025_actual_usd"], 200.0)
        self.assertEqual(forecast["q1_2026_reference_usd"], 440.0)
        self.assertEqual(forecast["q1_2026_simple_yoy_usd"], 184.4)
        self.assertEqual(forecast["acceptance_range_usd"], [387.2, 492.8])
        self.assertIn("184.4", forecast["method"])
        self.assertIn("12%", forecast["method"])
        reference_trace = self.report["metrics"]["forecast"]["q1_2026_reference_usd"]
        self.assertEqual(reference_trace["value"], 440.0)
        self.assertEqual(reference_trace["rule"], "forecast.quarter")
        self.assertEqual(reference_trace["version"], "harbor_hearth@1.0.0")

    def test_ruleset_variants_safe_formula_and_validation(self):
        rules, _ = load_ruleset("harbor_hearth")
        base_hash = self.report["rules_hash"]

        no_fx = {name: frame.copy() for name, frame in self.tables.items()}
        no_fx["fx_rates"] = no_fx["fx_rates"][no_fx["fx_rates"]["month"] != "2025-07"]
        with self.assertRaisesRegex(ValueError, "Missing FX rate"):
            compute_metrics(no_fx)

        no_tickets = {name: frame.copy() for name, frame in self.tables.items()}
        del no_tickets["support_tickets"]
        with self.assertRaisesRegex(ValueError, "Missing required table"):
            compute_metrics(no_tickets)

        bad_column = {name: frame.copy() for name, frame in self.tables.items()}
        bad_column["products"] = bad_column["products"].drop(columns=["unit_cost"])
        with self.assertRaisesRegex(ValueError, "Ruleset column mapping missing"):
            compute_metrics(bad_column)

        tmp = tempfile.mkdtemp(prefix="metric_rules_")
        try:
            variant = json.loads(json.dumps(rules))
            variant["revenue"]["bulk_threshold"] = 3
            (Path(tmp) / "custom.json").write_text(json.dumps(variant), encoding="utf-8")
            bad_formula = json.loads(json.dumps(rules))
            bad_formula["revenue"]["item_net_formula"] = "__import__('os').system('echo hacked')"
            (Path(tmp) / "bad_formula.json").write_text(json.dumps(bad_formula), encoding="utf-8")
            (Path(tmp) / "broken.json").write_text(json.dumps({"name": "broken"}), encoding="utf-8")

            with patch.object(metric_engine, "RULES_DIR", Path(tmp)):
                listed = metric_engine.list_rulesets()
                self.assertEqual({item["name"] for item in listed}, {"harbor_hearth"})

                custom = compute_metrics(self.tables, "custom")
                self.assertEqual(custom["ruleset"], "harbor_hearth")
                self.assertEqual(custom["rules_file"], "custom.json")
                self.assertNotEqual(custom["rules_hash"], base_hash)
                self.assertEqual(custom["values"]["revenue"]["bulk_orders"], 3)
                self.assertEqual(custom["values"]["revenue"]["bulk_revenue_usd"], 593.0)
                self.assertEqual(custom["values"]["revenue"]["bulk_revenue_share_pct"], 35.3)

                with self.assertRaisesRegex(ValueError, "Unsupported formula expression"):
                    compute_metrics(self.tables, "bad_formula")
                with self.assertRaisesRegex(ValueError, "missing section"):
                    load_ruleset("broken")
                with self.assertRaises(FileNotFoundError):
                    load_ruleset("missing_ruleset")
                with self.assertRaises(ValueError):
                    load_ruleset("../harbor_hearth")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class MetricApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="metric_jobs_")
        self._orig_jobs_dir = jm.JOBS_DIR
        jm.JOBS_DIR = Path(self._tmp)
        self.app = FastAPI()
        self.app.include_router(metrics_router.router, prefix="/metrics")
        self.app.dependency_overrides[get_current_user] = lambda: TokenData(
            user_id="u1", email="u1@x.com", exp=datetime(2030, 1, 1)
        )
        self.client = _SyncAsgiClient(self.app)

    def tearDown(self):
        self.client.close()
        jm.JOBS_DIR = self._orig_jobs_dir
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _store_job(self, job_id: str):
        tables = _synthetic_tables()
        loaded = [(f"{name}.csv", b"", frame) for name, frame in tables.items()]
        payload = build_job_data(loaded)
        jm.create_job(job_id)
        jm.save_job_data(job_id, payload)
        return payload

    def test_ruleset_endpoints(self):
        listed = self.client.get("/metrics/rulesets")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()["rulesets"][0]["name"], "harbor_hearth")
        self.assertEqual(listed.json()["rulesets"][0]["version"], "1.0.0")

        detail = self.client.get("/metrics/rulesets/harbor_hearth")
        self.assertEqual(detail.status_code, 200, detail.text)
        body = detail.json()
        self.assertEqual(body["rules_file"], "harbor_hearth.yaml")
        self.assertEqual(body["rules"]["revenue"]["bulk_threshold"], 20)
        self.assertEqual(body["rules"]["currency"]["join_on"], "order_month")
        self.assertEqual(self.client.get("/metrics/rulesets/nope").status_code, 404)

    def test_run_cache_and_top_level_storage(self):
        job_id = "metrics-job"
        self._store_job(job_id)
        self.assertNotIn("metrics", jm.get_job(job_id))

        response = self.client.post(f"/metrics/jobs/{job_id}/run")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertFalse(body["cached"])
        report = body["report"]
        self.assertEqual(report["ruleset"], "harbor_hearth")
        self.assertEqual(report["version"], "harbor_hearth@1.0.0")
        self.assertEqual(report["values"]["revenue"]["annual"]["2024"]["revenue_usd"], 859.0)
        self.assertEqual(report["metrics"]["revenue"]["annual"]["2024"]["revenue_usd"]["rule"], "revenue.item_net_formula")

        job = jm.get_job(job_id)
        self.assertIn("metrics", job)
        self.assertNotIn("metrics", job["data"])
        self.assertEqual(job["metrics"]["ruleset"], "harbor_hearth")

        fetched = self.client.get(f"/metrics/jobs/{job_id}")
        self.assertEqual(fetched.status_code, 200, fetched.text)
        self.assertTrue(fetched.json()["cached"])
        self.assertEqual(fetched.json()["report"]["values"], report["values"])

        rerun = self.client.post(f"/metrics/jobs/{job_id}/run", json={"ruleset": "harbor_hearth"})
        self.assertEqual(rerun.status_code, 200, rerun.text)
        self.assertFalse(rerun.json()["cached"])

        self.assertEqual(self.client.post(f"/metrics/jobs/{job_id}/run", json={"ruleset": "missing"}).status_code, 404)
        self.assertEqual(self.client.get(f"/metrics/jobs/{job_id}?ruleset=missing").status_code, 404)
        self.assertEqual(jm.get_job(job_id)["metrics"]["ruleset"], "harbor_hearth")
        self.assertEqual(self.client.post("/metrics/jobs/no-such-job/run").status_code, 404)
        self.assertEqual(self.client.get("/metrics/jobs/no-such-job").status_code, 404)

        # An EDA progress save replaces job["data"] but must keep the metrics report.
        jm.save_job_data(job_id, {"filename": "orders.csv", "data": {"order_id": ["O1"]}, "rows": 1})
        job = jm.get_job(job_id)
        self.assertIn("metrics", job)
        self.assertNotIn("metrics", job["data"])

    def test_lazy_get_and_validation_errors(self):
        job_id = "lazy-job"
        self._store_job(job_id)
        first = self.client.get(f"/metrics/jobs/{job_id}")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertFalse(first.json()["cached"])
        self.assertIn("metrics", jm.get_job(job_id))
        second = self.client.get(f"/metrics/jobs/{job_id}")
        self.assertTrue(second.json()["cached"])

        legacy_id = "legacy-single-table"
        jm.create_job(legacy_id)
        jm.save_job_data(legacy_id, {
            "filename": "orders.csv",
            "data": {"order_id": ["O1"], "amount": [10]},
            "columns": ["order_id", "amount"],
            "rows": 1,
        })
        for response in (
            self.client.get(f"/metrics/jobs/{legacy_id}"),
            self.client.post(f"/metrics/jobs/{legacy_id}/run"),
        ):
            self.assertEqual(response.status_code, 422, response.text)
            self.assertIn("Missing required table", response.json()["detail"])
        self.assertNotIn("metrics", jm.get_job(legacy_id))


@unittest.skipUnless(BENCHMARK_DIR.is_dir() and GROUND_TRUTH.is_file(), "benchmark dataset not present")
class BenchmarkMetricsTests(unittest.TestCase):
    def test_harbor_hearth_matches_ground_truth_and_every_number_is_traced(self):
        from app.agents.file_processor import read_table

        loaded = []
        for csv_path in sorted(BENCHMARK_DIR.glob("*.csv")):
            content = csv_path.read_bytes()
            loaded.append((csv_path.name, content, read_table(content, csv_path.name)))
        payload = build_job_data(loaded)
        frames = {name: df for name, (_, _, df) in zip(payload["tables"].keys(), loaded)}
        report = compute_metrics(frames, "harbor_hearth")
        values = report["values"]
        ground_truth = json.loads(GROUND_TRUTH.read_text(encoding="utf-8"))

        diffs = []
        checked = 0

        def compare(path, actual, expected):
            nonlocal checked
            if isinstance(expected, dict):
                if not isinstance(actual, dict):
                    diffs.append((path, type(actual).__name__, "dict"))
                    return
                for key, value in expected.items():
                    if key not in actual:
                        diffs.append((f"{path}.{key}", "<missing>", "<present>"))
                    else:
                        compare(f"{path}.{key}", actual[key], value)
            elif isinstance(expected, list):
                if not isinstance(actual, list):
                    diffs.append((path, type(actual).__name__, "list"))
                    return
                if len(actual) != len(expected):
                    diffs.append((f"{path}.length", len(actual), len(expected)))
                    return
                for index, (left, right) in enumerate(zip(actual, expected)):
                    compare(f"{path}[{index}]", left, right)
            elif isinstance(expected, (int, float)) and not isinstance(expected, bool):
                checked += 1
                if (
                    not isinstance(actual, (int, float))
                    or isinstance(actual, bool)
                    or abs(float(actual) - float(expected)) > 0.02 + abs(float(expected)) * 1e-6
                ):
                    diffs.append((path, actual, expected))
            elif actual != expected:
                diffs.append((path, actual, expected))

        # The dq section is produced by the separate deterministic DQ engine.
        compare("", values, {key: value for key, value in ground_truth.items() if key != "dq"})
        self.assertEqual(diffs, [])
        self.assertGreater(checked, 450)

        leaves = list(_walk_trace(report["metrics"]))
        bare = [path for path, node in leaves if not isinstance(node, dict)]
        self.assertEqual(bare, [])
        self.assertEqual(unwrap_metrics(report["metrics"]), values)
        versions = {node["version"] for _, node in leaves if isinstance(node, dict)}
        self.assertEqual(versions, {"harbor_hearth@1.0.0"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
