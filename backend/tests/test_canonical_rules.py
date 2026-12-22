"""Deterministic pytest checks for every canonical Harbor & Hearth rule.

These tests run without network, LLM calls or the server; each canonical rule
(cleaning, statuses, FX, revenue formula, cohorts/CAC/LTV/payback, retention,
churn, bulk threshold, promotions, products, support, anomalies, forecast)
has a focused assertion against the synthetic fixture and benchmark dataset.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from app.core import metric_engine
from app.core.anomaly import apply_bulk_order_rule, is_bulk_order
from app.core.dq_engine import run_dq
from app.core.forecast import build_forecast_section
from app.core.security import TokenData
from app.routers import evals as evals_router
from evals import runner as eval_runner

ROOT = Path(__file__).resolve().parents[2]


def _values(tables):
    return metric_engine.compute_metrics(tables)["values"]


def _by_key(items, key):
    return {item[key]: item for item in items}


# ---------------------------------------------------------------------------
# Cleaning rules
# ---------------------------------------------------------------------------

def test_rule_customer_dedupe_keeps_earliest_valid_date_then_lowest_id(synthetic_tables):
    engine, rules, _ = metric_engine.prepare_engine(synthetic_tables)
    assert set(engine.valid_customer_ids) == {"C1", "C2", "C3", "C4", "C5", "C6", "C7"}
    # Email is trimmed/lowercased; C1 has the earliest valid signup date, so
    # C1DUP (later valid date) and C1BAD (invalid date) collapse onto C1.
    assert engine.id_map["C1DUP"] == "C1"
    assert engine.id_map["C1BAD"] == "C1"
    assert engine.customer_attrs.loc["C1", "channel_norm"] == "Google Ads"


def test_rule_order_exact_dedupe_and_invalid_dates_are_dropped(synthetic_tables):
    engine, _, _ = metric_engine.prepare_engine(synthetic_tables)
    orders = engine.orders
    assert len(orders) == 20
    assert orders["id"].is_unique
    assert {"O1", "O2"}.issubset(set(orders["id"]))
    assert "O14" not in set(orders["id"])  # 2025-02-30 invalid date
    assert orders["order_dt"].notna().all()


def test_rule_item_validation_and_blank_discount_is_zero(synthetic_tables):
    engine, _, _ = metric_engine.prepare_engine(synthetic_tables)
    items = engine.items
    # Raw 27 rows minus 6 invalid rows (qty<=0/blank, price<=0, unknown product,
    # out-of-range discounts) leaves 21 valid item lines.
    assert len(items) == 21
    assert (items["qty"] > 0).all()
    assert (items["price"] > 0).all()
    assert ((items["discount"] >= 0) & (items["discount"] <= 100)).all()
    # The blank discount on (O1, P2) is treated as 0, so P2 remains in the items.
    assert set(items.loc[items["order_id"] == "O1", "product_id"]) == {"P1", "P2"}
    p2_row = items[(items["order_id"] == "O1") & (items["product_id"] == "P2")].iloc[0]
    assert p2_row["discount"] == 0


# ---------------------------------------------------------------------------
# Statuses, currency, revenue formula
# ---------------------------------------------------------------------------

def test_rule_status_semantics_and_return_scope(synthetic_tables):
    values = _values(synthetic_tables)
    revenue = values["revenue"]
    assert revenue["completed_orders"] == 16
    assert revenue["returned_orders"] == 1
    assert revenue["refunded_orders"] == 1
    assert revenue["cancelled_orders"] == 1
    assert revenue["pending_orders"] == 1
    assert revenue["return_refund_rate_pct"] == 11.1
    # Returned/refunded earn zero; cancelled/pending are excluded from revenue.
    monthly = _by_key(revenue["monthly"], "month")
    assert monthly["2024-06"]["revenue_usd"] == 0.0
    assert monthly["2024-06"]["orders"] == 0


def test_rule_order_month_fx_blank_currency_and_net_revenue_formula(synthetic_tables):
    engine, _, _ = metric_engine.prepare_engine(synthetic_tables)
    values = _values(synthetic_tables)
    order = engine.orders.set_index("id")
    # O1: EUR converted at Jan-2024 rate 1.2.
    assert order.loc["O1", "rate"] == 1.2
    assert order.loc["O1", "currency_norm"] == "EUR"
    # Blank currency defaults to USD (O16 in Feb-2024).
    assert order.loc["O16", "currency_norm"] == "USD"
    # O1 net = (2*100*(1-10/100)*1.2) + (1*50*1*1.2) + shipping 10*1.2 = 288.
    assert order.loc["O1", "revenue_usd"] == 288.0
    # O2: 20*10 USD + 5 shipping = 205 (bulk, blank->USD currency).
    assert order.loc["O2", "revenue_usd"] == 205.0
    monthly = _by_key(values["revenue"]["monthly"], "month")
    assert monthly["2024-01"]["revenue_usd"] == 288.0
    assert values["revenue"]["annual"]["2024"]["revenue_usd"] == 859.0
    assert values["revenue"]["aov_usd"] == 104.94


def test_rule_bulk_order_threshold_is_reusable(synthetic_tables):
    values = _values(synthetic_tables)
    revenue = values["revenue"]
    assert revenue["bulk_orders"] == 1
    assert revenue["bulk_revenue_usd"] == 205.0
    assert revenue["bulk_revenue_share_pct"] == 12.2
    assert revenue["bulk_avg_order_value"] == 205.0
    assert is_bulk_order(20, 20)
    assert is_bulk_order(21, 20)
    assert not is_bulk_order(19.99, 20)
    # Reusable helper flags the same order O2 reached via items quantities.
    engine, _, _ = metric_engine.prepare_engine(synthetic_tables)
    total_qty, flags = apply_bulk_order_rule(
        engine.orders["id"],
        engine.items["order_id"],
        engine.items["qty"],
        threshold=20,
    )
    assert flags.sum() == 1
    assert total_qty[engine.orders["id"] == "O2"].iloc[0] >= 20


# ---------------------------------------------------------------------------
# Channels / cohorts / retention / churn
# ---------------------------------------------------------------------------

def test_rule_new_customer_cac_ltv12_and_payback(synthetic_tables):
    channels = _values(synthetic_tables)["channels"]
    annual_2024 = channels["annual"]["2024"]
    assert annual_2024["total_new_customers"] == 5
    assert annual_2024["total_spend_usd"] == 320.0
    assert annual_2024["blended_cac_usd"] == 64.0
    rows = _by_key(annual_2024["rows"], "channel")
    assert rows["Google Ads"]["cac_usd"] == 200.0
    assert rows["Meta"]["cac_usd"] == 30.0
    assert rows["Organic"]["cac_usd"] is None
    cohort = _by_key(channels["cohort_2024"], "channel")
    assert cohort["Meta"]["ltv12_usd"] == 210.5
    assert cohort["Meta"]["ltv_cac_ratio"] == 7.02
    assert cohort["Meta"]["payback_month"] == 1
    assert cohort["Google Ads"]["ltv12_usd"] == 298.0
    assert cohort["Google Ads"]["payback_month"] is None
    assert cohort["Email"]["ltv12_usd"] == 0.0


def test_rule_retention_cohorts_and_churn_cutoff(synthetic_tables):
    retention = _values(synthetic_tables)["retention"]
    overall = retention["overall_2024"]
    assert (overall["cohort_size"], overall["M1"], overall["M3"], overall["M6"], overall["M12"]) == (
        5, 20.0, 0.0, 20.0, 20.0,
    )
    assert retention["repeat_rate_12m_pct"] == 80.0
    # Churn: 2024 H1/full cohort with no completed order on/after 2025-07-04.
    assert retention["churn_rate_pct"] == 60.0
    assert retention["churn_cohort_size"] == 5
    churn = _by_key(retention["churn_by_channel"], "channel")
    assert churn["Meta"]["churn_pct"] == 100.0
    assert churn["TikTok"]["churn_pct"] == 0.0


# ---------------------------------------------------------------------------
# Discounts / products / support / anomalies / forecast
# ---------------------------------------------------------------------------

def test_rule_promotions_and_discount_buckets(synthetic_tables):
    discounts = _values(synthetic_tables)["discounts"]
    assert discounts["completed_items"] == 17
    assert discounts["effective_discount_pct"] == 3.4
    assert discounts["discounted_item_share_pct"] == 17.6
    assert discounts["discounted_revenue_share_pct"] == 18.9
    assert discounts["promo_order_share_pct"] == 6.7
    # Promo AOV comparisons exclude bulk orders.
    assert discounts["promo_orders_aov_usd"] == 288.0
    assert discounts["nonpromo_orders_aov_usd"] == 84.71
    assert discounts["promo_margin_pct"] == 52.2
    assert discounts["nonpromo_margin_pct"] == 37.1
    assert discounts["top_promo_codes"] == [{"code": "SAVE10", "orders": 1}]
    buckets = _by_key(discounts["buckets"], "bucket")
    assert (buckets["0%"]["items"], buckets["0%"]["revenue_usd"], buckets["0%"]["gross_margin_pct"]) == (
        14, 1340.0, -13.1,
    )
    assert (buckets["1-15%"]["items"], buckets["1-15%"]["revenue_usd"]) == (1, 216.0)
    assert (buckets["16-30%"]["items"], buckets["16-30%"]["revenue_usd"]) == (2, 96.0)
    assert buckets["31-50%"]["items"] == 0
    assert buckets[">50%"]["items"] == 0


def test_rule_product_category_margins_returns_and_launches(synthetic_tables):
    products = _values(synthetic_tables)["products"]
    categories = _by_key(products["categories"], "category")
    lighting = categories["Lighting"]
    assert (lighting["revenue_usd"], lighting["units_sold"], lighting["gross_margin_pct"]) == (
        1486.0, 38, -4.0,
    )
    assert (lighting["return_rate_pct"], lighting["revenue_share_pct"], lighting["tickets_per_1k_orders"]) == (
        7.1, 90.0, 187.5,
    )
    assert products["new_2025_launch_revenue_share_pct"] == 16.7
    assert [row["product_id"] for row in products["top_products"]] == ["P1", "P2", "P3"]
    assert products["top_products"][0]["revenue_usd"] == 1366.0
    assert products["lighting_vs_others"] == {
        "lighting_return_rate_pct": 7.1,
        "other_categories_avg_return_rate_pct": 20.0,
        "lighting_tickets_per_1k_orders": 187.5,
        "other_categories_avg_tickets_per_1k_orders": 200.0,
        "lighting_margin_pct": -4.0,
    }


def test_rule_support_ticket_rate_sla_and_csat(synthetic_tables):
    support = _values(synthetic_tables)["support"]
    assert (support["tickets"], support["valid_created_at"]) == (4, 3)
    assert support["tickets_per_1k_orders"] == 200.0
    assert support["tickets_per_1k_2024"] == 153.8
    assert support["tickets_per_1k_2025"] == 166.7
    assert support["sla_breach_rate_pct"] == 66.7
    assert support["avg_first_response_h"] == 20.7
    assert support["avg_resolution_h"] == 60.0
    assert support["csat_avg"] == 4.5
    assert support["csat_response_rate_pct"] == 66.7
    assert support["open_ticket_share_pct"] == 66.7
    issues = _by_key(support["issue_mix"], "issue")
    assert issues["Delivery delay"]["count"] == 1
    assert issues["Delivery delay"]["share_pct"] == 25.0
    assert support["priority_mix"] == {"High": 33.3, "Low": 33.3, "Urgent": 33.3}


def test_rule_anomaly_spend_spike_adjustment_and_bulk(synthetic_tables):
    anomalies = _values(synthetic_tables)["anomalies"]
    assert anomalies["tiktok_nov_2025_spend_usd"] == 700.0
    assert anomalies["tiktok_may_oct_2025_median_usd"] == 100.0
    assert anomalies["tiktok_nov_ratio_vs_median"] == 7.0
    assert anomalies["tiktok_2025_total_spend_usd"] == 1300.0
    assert anomalies["tiktok_2025_excess_if_nov_normal"] == 600.0
    assert anomalies["tiktok_share_of_2025_spend_pct"] == 76.5
    assert anomalies["adjusted_2025_spend_ex_anomaly_usd"] == 1100.0
    assert anomalies["adjusted_2025_blended_cac_usd"] == 1100.0
    assert anomalies["tiktok_adjusted_2025_spend_usd"] == 700.0
    assert anomalies["tiktok_adjusted_2025_cac_usd"] == 0.0
    assert anomalies["spend_growth_2025_reported_pct"] == 431.2
    assert anomalies["spend_growth_2025_ex_anomaly_pct"] == 243.8
    efficiency = anomalies["marketing_efficiency"]
    assert efficiency["2024"]["spend_pct_of_revenue"] == 37.3
    assert efficiency["2025"]["revenue_per_spend_dollar"] == 0.42
    assert efficiency["h2_spend_2025_usd"] == 1100.0
    assert efficiency["h2_spend_growth_2025_vs_2024_pct"] == 816.7
    assert efficiency["h2_revenue_growth_2025_vs_2024_pct"] == 58.2
    assert anomalies["bulk_orders_completed"] == 1
    assert anomalies["return_refund_rate_by_year_pct"] == {"2023": 0.0, "2024": 18.2, "2025": 0.0}
    detector = anomalies["detector_report"]
    assert detector["detectors"] == ["robust_z", "iqr", "stl_residual"]
    assert detector["summary"]["months_checked"] == 30


def test_rule_forecast_reference_simple_yoy_and_acceptance_range(synthetic_tables):
    report = metric_engine.compute_metrics(synthetic_tables)
    forecast = report["values"]["forecast"]
    assert forecast["q1_2025_actual_usd"] == 220.0
    assert forecast["q4_2024_actual_usd"] == 100.0
    assert forecast["q4_2025_actual_usd"] == 200.0
    assert forecast["q1_2026_reference_usd"] == 440.0
    assert forecast["q1_2026_simple_yoy_usd"] == 184.4
    assert forecast["acceptance_range_usd"] == [387.2, 492.8]
    assert "184.4" in forecast["method"] and "12%" in forecast["method"]
    trace = report["metrics"]["forecast"]["q1_2026_reference_usd"]
    assert (trace["value"], trace["rule"], trace["version"]) == (
        440.0, "forecast.quarter", "harbor_hearth@1.0.0"
    )
    timeseries = forecast["timeseries"]
    assert timeseries["backtest"]["folds"] == 12
    assert set(timeseries["methods"]) == {"seasonal_naive", "ets", "linear_trend_seasonality"}
    assert build_forecast_section([
        {"month": f"2024-{m:02d}", "revenue_usd": 10.0 + m}
        for m in range(1, 13)
    ])["methods"]["seasonal_naive"]["forecast_usd"] > 0


def test_rule_metric_traceability_and_rules_hash(synthetic_tables):
    report = metric_engine.compute_metrics(synthetic_tables)
    assert report["ruleset"] == "harbor_hearth"
    assert report["version"] == "harbor_hearth@1.0.0"
    assert len(report["rules_hash"]) == 64
    assert report["rules_file"] == "harbor_hearth.yaml"
    assert metric_engine.unwrap_metrics(report["metrics"]) == report["values"]
    leaves = []

    def walk(node):
        if isinstance(node, dict):
            if set(node) == {"value", "rule", "query", "version"}:
                leaves.append(node)
                return
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(report["metrics"])
    assert len(leaves) > 250
    assert {leaf["version"] for leaf in leaves} == {"harbor_hearth@1.0.0"}
    assert all(leaf["rule"] and leaf["query"] for leaf in leaves)


def test_ruleset_validation_and_deterministic_dq_counts(synthetic_tables):
    rules, _ = metric_engine.load_ruleset("harbor_hearth")
    variant = json.loads(json.dumps(rules))
    variant["revenue"]["bulk_threshold"] = 3
    metric_engine.validate_ruleset_data(variant, "variant")
    with pytest.raises(ValueError, match="missing section"):
        metric_engine.validate_ruleset_data({"name": "broken"}, "broken")
    report = run_dq(synthetic_tables)
    assert report["summary"]["tables"] == 7
    assert any(issue["issue"] == "duplicate_rows" and issue["table"] == "orders" for issue in report["issues"])


# ---------------------------------------------------------------------------
# Benchmark dataset end-to-end canonical expectations
# ---------------------------------------------------------------------------

def test_benchmark_canonical_rules_match_answer_key(benchmark_frames):
    report = metric_engine.compute_metrics(benchmark_frames)
    values = report["values"]
    ground_truth = json.loads((ROOT / "benchmark_harbor_hearth" / "ground_truth.json").read_text(encoding="utf-8"))

    # Every non-DQ answer-key leaf matches (489 numeric leaves).
    diffs = []

    def compare(expected, actual, path=""):
        if isinstance(expected, dict):
            for key, value in expected.items():
                if key not in actual:
                    diffs.append(f"{path}.{key} missing")
                else:
                    compare(value, actual[key], f"{path}.{key}")
        elif isinstance(expected, list):
            if len(expected) != len(actual):
                diffs.append(f"{path} length")
            else:
                for index, (left, right) in enumerate(zip(expected, actual)):
                    compare(left, right, f"{path}[{index}]")
        elif isinstance(expected, (int, float)) and not isinstance(expected, bool):
            if abs(float(actual) - float(expected)) > 0.02 + abs(float(expected)) * 1e-6:
                diffs.append(f"{path}: {actual} != {expected}")
        elif actual != expected:
            diffs.append(f"{path}: {actual!r} != {expected!r}")

    compare({key: value for key, value in ground_truth.items() if key != "dq"}, values)
    assert diffs == []
    assert values["revenue"]["annual"]["2025"]["revenue_usd"] == pytest.approx(3688134.4, abs=0.01)
    assert values["retention"]["churn_rate_pct"] == 81.5
    assert values["forecast"]["q1_2026_reference_usd"] == pytest.approx(963690.93, abs=0.01)
    assert values["anomalies"]["tiktok_nov_ratio_vs_median"] == 12.0


def test_benchmark_validation_gates_pass(benchmark_frames):
    from app.core.validation import run_validation_gates

    report = run_validation_gates(benchmark_frames)
    assert report["passed"] is True
    assert report["summary"] == {"total": 5, "passed": 5, "failed": 0}


# ---------------------------------------------------------------------------
# Evals / CI helpers
# ---------------------------------------------------------------------------

def test_eval_results_router_summary_and_nightly_min_score_gate():
    token = TokenData(user_id="ci", email="ci@x.com", exp=datetime(2030, 1, 1))
    result = evals_router.list_eval_runs(5, token)
    assert "runs" in result

    fake_low = {
        "run_id": "low",
        "summary": {
            "overall": {"score": 0.5, "passed": 5, "total": 10},
            "by_section": {"revenue": {"score": 0.5, "passed": 5, "total": 10}},
            "by_kind": {"numeric_exact": {"score": 0.5, "passed": 5, "total": 10}},
        },
    }
    from unittest.mock import patch
    with patch.object(eval_runner, "run_eval", return_value=fake_low):
        assert eval_runner.main(["--no-save", "--no-compare", "--min-score", "0.9"]) == 1
        assert eval_runner.main(["--no-save", "--no-compare"]) == 0
        assert eval_runner.main(["--no-save", "--no-compare", "--min-score", "0.4"]) == 0