"""Structured analyst report builder (benchmark section layout -> MD/PDF).

The builder consumes the same structured JSON the eval harness grades
(`{"metrics": ..., "dq": ..., "dataset": ..., "meta": ...}`), produces a
sectioned report with raw tables and chart specs, and renders it to Markdown
(with SVG chart assets) and PDF without third-party PDF/chart dependencies.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

REPORT_TITLE = "Harbor & Hearth FY2026 Growth Review"
CHART_COLORS = ("#2f6fed", "#e07b39", "#2a9d8f", "#9b5de5", "#d1495b", "#6c757d")
_PAID_ORDER = ("Google Ads", "Meta", "TikTok", "Email", "Affiliate", "Influencer")


# ---------------------------------------------------------------------------
# DQ normalization (shared with evals/pipeline.py)
# ---------------------------------------------------------------------------

def _issue_index(dq_report: dict[str, Any]) -> dict[tuple, list[dict[str, Any]]]:
    index: dict[tuple, list[dict[str, Any]]] = {}
    for issue in dq_report.get("issues", []):
        key = (issue.get("table"), issue.get("issue"), issue.get("column"))
        index.setdefault(key, []).append(issue)
    return index


def _find_issue(
    index: dict[tuple, list[dict[str, Any]]],
    table: str,
    issue: str,
    column: str | None = None,
    **details: Any,
) -> dict[str, Any] | None:
    for item in index.get((table, issue, column), []):
        item_details = item.get("details") or {}
        if all(item_details.get(key) == value for key, value in details.items()):
            return item
    return None


def normalize_dq(dq_report: dict[str, Any]) -> dict[str, Any]:
    """Map DQ engine findings onto the ground_truth['dq'] field names.

    Only facts actually emitted by the DQ report are populated; fields the
    pipeline does not produce (canonical label counts, order value mixes) are
    left as null/absent so the benchmark scores the gap honestly.
    """
    index = _issue_index(dq_report)
    rows = {
        item.get("name"): item.get("rows")
        for item in dq_report.get("tables", [])
        if isinstance(item, dict)
    }

    def issue(table, name, column=None, **details):
        return _find_issue(index, table, name, column, **details)

    def count(table, name, column=None, **details):
        item = issue(table, name, column, **details)
        return item.get("count") if item else None

    def detail(table, name, column, key, **details):
        item = issue(table, name, column, **details)
        return (item.get("details") or {}).get(key) if item else None

    def pct(table, name, column=None, **details):
        item = issue(table, name, column, **details)
        return item.get("pct_of_rows") if item else None

    customer_email_dup = ("customers", "duplicate_key", "email")
    customers = {
        "rows": rows.get("customers"),
        "duplicate_rows": count("customers", "duplicate_key", "email"),
        "unique_customers": detail(*customer_email_dup, "unique_values"),
        "duplicate_share_pct": pct("customers", "duplicate_key", "email"),
        "invalid_signup_dates": count("customers", "invalid_dates", "signup_date"),
        "raw_country_values": detail("customers", "inconsistent_labels", "country", "raw_values"),
        "canonical_countries": detail("customers", "inconsistent_labels", "country", "canonical_values"),
        "raw_channel_values": detail("customers", "inconsistent_labels", "acquisition_channel", "raw_values"),
        "canonical_channels": detail("customers", "inconsistent_labels", "acquisition_channel", "canonical_values"),
        "raw_tier_values": detail("customers", "inconsistent_labels", "loyalty_tier", "raw_values"),
        "missing_tier": count("customers", "missing_values", "loyalty_tier"),
        "missing_age": count("customers", "missing_values", "age"),
        "sentinel_age_999": count("customers", "sentinel_value", "age", sentinel=999),
        "sentinel_age_0": count("customers", "sentinel_value", "age", sentinel=0),
    }

    orders = {
        "rows": rows.get("orders"),
        "exact_duplicate_rows": count("orders", "duplicate_rows"),
        "unique_orders": detail("orders", "duplicate_key", "order_id", "unique_values"),
        "invalid_order_dates": count("orders", "invalid_dates", "order_date"),
        "orphan_orders": count("orders", "orphan_reference", "customer_id"),
        "orphan_share_pct": pct("orders", "orphan_reference", "customer_id"),
        "blank_currency": count("orders", "missing_values", "currency"),
        "blank_shipping_fee": count("orders", "missing_values", "shipping_fee"),
    }

    item_invalid_counts = [
        count("order_items", "nonpositive_or_missing", "quantity"),
        count("order_items", "nonpositive_or_missing", "unit_price"),
        count("order_items", "orphan_reference", "product_id"),
    ]
    items = {
        "rows": rows.get("order_items"),
        "invalid_rows": sum(item_invalid_counts) if all(v is not None for v in item_invalid_counts) else None,
        "nonpositive_or_blank_qty": item_invalid_counts[0],
        "zero_or_blank_price": item_invalid_counts[1],
        "unknown_product": item_invalid_counts[2],
        "blank_discount": count("order_items", "missing_values", "discount_pct"),
    }

    tickets = {
        "rows": rows.get("support_tickets"),
        "invalid_created_at": count("support_tickets", "invalid_dates", "created_at"),
        "missing_resolution_hours": count("support_tickets", "missing_values", "resolution_hours"),
        "missing_csat": count("support_tickets", "missing_values", "csat"),
    }

    products = {
        "rows": rows.get("products"),
        "inactive": count("products", "false_flag_rows", "active"),
    }

    return {
        "customers": customers,
        "orders": orders,
        "items": items,
        "tickets": tickets,
        "products": products,
        "fx_rows": rows.get("fx_rates"),
        "spend_rows": rows.get("marketing_spend"),
    }


def build_structured_output(
    job_data: dict[str, Any],
    dq_report: dict[str, Any],
    metrics_report: dict[str, Any],
) -> dict[str, Any]:
    """Combine job schema, normalized DQ and metric values into one JSON doc.

    This is the canonical structured document the eval harness grades; the
    report builder keeps `metrics`/`dq` at the top level of its own JSON so
    the rendered analyst report is itself directly gradeable.
    """
    values = metrics_report.get("values") or {}
    tables = [item for item in dq_report.get("tables", []) if isinstance(item, dict)]
    return {
        "dataset": {
            "tables": tables,
            "primary_table": job_data.get("primary_table") or (tables[0]["name"] if tables else None),
            "relationship_count": len(job_data.get("relationships") or []),
        },
        "dq": normalize_dq(dq_report),
        "metrics": values,
        "meta": {
            "ruleset": metrics_report.get("ruleset"),
            "version": metrics_report.get("version"),
            "rules_hash": metrics_report.get("rules_hash"),
            "rules_file": metrics_report.get("rules_file"),
            "dq_version": dq_report.get("version"),
            "metric_sections": sorted(values.keys()),
            "forecast_acceptance_range_usd": (values.get("forecast") or {}).get("acceptance_range_usd"),
        },
    }


def structured_from_job(
    job_data: dict[str, Any],
    metrics_report: dict[str, Any],
    dq_report: dict[str, Any],
) -> dict[str, Any]:
    """Build the canonical structured output document from stored job reports."""
    return build_structured_output(job_data, dq_report, metrics_report)


# ---------------------------------------------------------------------------
# Formatting + structured report construction
# ---------------------------------------------------------------------------

def _money(value: float | int | None) -> str:
    if value is None:
        return "-"
    return f"${value:,.0f}"


def _money2(value: float | int | None) -> str:
    if value is None:
        return "-"
    return f"${value:,.2f}"


def _pct(value: float | int | None, digits: int = 1) -> str:
    if value is None:
        return "-"
    return f"{value:.{digits}f}%"


def _signed_pct(value: float | int | None, digits: int = 1) -> str:
    if value is None:
        return "-"
    return f"{value:+.{digits}f}%"


def _num1(value: float | int | None) -> str:
    if value is None:
        return "-"
    return f"{value:,.1f}"


def _num2(value: float | int | None) -> str:
    if value is None:
        return "-"
    return f"{value:,.2f}"


def _int(value: float | int | None) -> str:
    if value is None:
        return "-"
    return f"{value:,.0f}"


def format_cell(value: Any, column: dict[str, Any], fmt_override: str | None = None) -> str:
    if value is None:
        return str(column.get("null_text", "-"))
    fmt = fmt_override or column.get("fmt", "text")
    if fmt == "text":
        return str(value)
    if isinstance(value, bool):
        return "Yes" if value else "No"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if fmt == "int":
        return f"{number:,.0f}"
    if fmt == "num1":
        return f"{number:,.1f}"
    if fmt == "num2":
        return f"{number:,.2f}"
    if fmt == "usd0":
        return f"${number:,.0f}"
    if fmt == "usd2":
        return f"${number:,.2f}"
    if fmt == "pct":
        return f"{number:.1f}%"
    if fmt == "ratio":
        return f"{number:.2f}x"
    if fmt == "payback":
        return f"{int(round(number))} mo"
    if fmt == "hours":
        return f"{number:.1f} h"
    return str(value)


def _p(text: str) -> dict[str, Any]:
    return {"type": "paragraph", "text": text}


def _bullets(items: list[str]) -> dict[str, Any]:
    return {"type": "bullets", "items": items}


def _table(
    table_id: str,
    title: str,
    columns: list[dict[str, Any]],
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    return {"type": "table", "id": table_id, "title": title, "columns": columns, "rows": rows}


def _chart(
    chart_id: str,
    title: str,
    chart_type: str,
    labels: list[Any],
    series: list[dict[str, Any]],
    unit: str = "count",
) -> dict[str, Any]:
    return {
        "type": "chart",
        "id": chart_id,
        "title": title,
        "chart_type": chart_type,
        "labels": labels,
        "series": series,
        "unit": unit,
    }


def _pick_rows(rows: list[dict[str, Any]] | None, *keys: str) -> list[dict[str, Any]]:
    """Project source rows onto the explicit table columns (keeps exports small)."""
    return [{key: row.get(key) for key in keys} for row in (rows or []) if isinstance(row, dict)]


def _dq_table(dq: dict[str, Any]) -> dict[str, Any]:
    spec = [
        ("customers", "Rows profiled", "rows", "int"),
        ("customers", "Duplicate emails (rows)", "duplicate_rows", "int"),
        ("customers", "Unique customers", "unique_customers", "int"),
        ("customers", "Duplicate share", "duplicate_share_pct", "pct"),
        ("customers", "Invalid signup dates", "invalid_signup_dates", "int"),
        ("customers", "Raw country labels", "raw_country_values", "int"),
        ("customers", "Canonical countries", "canonical_countries", "int"),
        ("customers", "Raw channel labels", "raw_channel_values", "int"),
        ("customers", "Canonical channels", "canonical_channels", "int"),
        ("customers", "Raw loyalty tier labels", "raw_tier_values", "int"),
        ("customers", "Missing loyalty tier", "missing_tier", "int"),
        ("customers", "Missing age", "missing_age", "int"),
        ("customers", "Age sentinel 999", "sentinel_age_999", "int"),
        ("customers", "Age sentinel 0", "sentinel_age_0", "int"),
        ("orders", "Rows profiled", "rows", "int"),
        ("orders", "Exact duplicate rows", "exact_duplicate_rows", "int"),
        ("orders", "Unique orders", "unique_orders", "int"),
        ("orders", "Invalid order dates", "invalid_order_dates", "int"),
        ("orders", "Orphan customer IDs", "orphan_orders", "int"),
        ("orders", "Orphan share", "orphan_share_pct", "pct"),
        ("orders", "Blank currency", "blank_currency", "int"),
        ("orders", "Blank shipping fee", "blank_shipping_fee", "int"),
        ("items", "Rows profiled", "rows", "int"),
        ("items", "Invalid item rows", "invalid_rows", "int"),
        ("items", "Non-positive / blank qty", "nonpositive_or_blank_qty", "int"),
        ("items", "Zero / blank price", "zero_or_blank_price", "int"),
        ("items", "Unknown product", "unknown_product", "int"),
        ("items", "Blank discount", "blank_discount", "int"),
        ("tickets", "Rows profiled", "rows", "int"),
        ("tickets", "Invalid created_at", "invalid_created_at", "int"),
        ("tickets", "Missing resolution hours", "missing_resolution_hours", "int"),
        ("tickets", "Missing CSAT", "missing_csat", "int"),
        ("products", "Rows profiled", "rows", "int"),
        ("products", "Inactive products", "inactive", "int"),
    ]
    rows = []
    for area, label, key, fmt in spec:
        value = (dq.get(area) or {}).get(key)
        if value is None:
            continue
        row = {"area": area, "check": label, "count": value}
        if fmt == "pct":
            row["_fmt"] = "pct"
        rows.append(row)
    columns = [
        {"key": "area", "label": "Area", "fmt": "text"},
        {"key": "check", "label": "Check", "fmt": "text"},
        {"key": "count", "label": "Count", "fmt": "int"},
    ]
    return _table("dq.findings", "Data quality findings", columns, rows)


def build_report(structured: dict[str, Any], title: str = REPORT_TITLE) -> dict[str, Any]:
    """Build the sectioned analyst report from structured pipeline output."""
    metrics = structured.get("metrics") or {}
    dq = structured.get("dq") or {}
    meta = structured.get("meta") or {}
    dataset = structured.get("dataset") or {}

    revenue = metrics.get("revenue") or {}
    channels = metrics.get("channels") or {}
    retention = metrics.get("retention") or {}
    products = metrics.get("products") or {}
    discounts = metrics.get("discounts") or {}
    support = metrics.get("support") or {}
    anomalies = metrics.get("anomalies") or {}
    forecast = metrics.get("forecast") or {}
    marketing = anomalies.get("marketing_efficiency") or {}

    sections: list[dict[str, Any]] = []

    # 1. Data quality memo
    dq_blocks: list[dict[str, Any]] = [
        _p(
            "Data quality was audited before trusting any metric. The counts below are deterministic "
            "profiler findings; the metric layer applies the documented cleaning rules before "
            "computing revenue and cohort figures."
        ),
        _dq_table(dq),
    ]
    sections.append({
        "id": "dq",
        "number": "1",
        "title": "Data Quality Memo",
        "blocks": dq_blocks,
    })

    # 2. Revenue performance
    annual = revenue.get("annual") or {}
    annual_rows = []
    for year in ("2023", "2024", "2025"):
        row = annual.get(year)
        if not isinstance(row, dict):
            continue
        annual_rows.append({
            "year": year,
            "revenue_usd": row.get("revenue_usd"),
            "orders": row.get("orders"),
            "aov_usd": row.get("aov"),
            "yoy_growth_pct": annual.get(f"yoy_{year}_pct"),
        })
    monthly = revenue.get("monthly") or []
    halves = revenue.get("halves") or {}
    top_months = revenue.get("top_months") or []
    rev_blocks: list[dict[str, Any]] = [
        _p("Revenue performance is reported net of discounts, in USD, on completed orders."),
        _table(
            "revenue.annual",
            "Annual view (net revenue, USD)",
            [
                {"key": "year", "label": "Year", "fmt": "text"},
                {"key": "revenue_usd", "label": "Net revenue", "fmt": "usd0"},
                {"key": "orders", "label": "Completed orders", "fmt": "int"},
                {"key": "aov_usd", "label": "AOV", "fmt": "usd2"},
                {"key": "yoy_growth_pct", "label": "YoY growth", "fmt": "pct"},
            ],
            annual_rows,
        ),
        _bullets([
            f"2025 net revenue {_money(annual.get('2025', {}).get('revenue_usd'))} "
            f"({_signed_pct(annual.get('yoy_2025_pct'))} YoY); 2024 grew "
            f"{_signed_pct(annual.get('yoy_2024_pct'))} on 2023.",
            f"2025 halves: H1 {_money(halves.get('2025_H1'))} "
            f"({_signed_pct(halves.get('h1_2025_vs_h1_2024_pct'))} YoY) and H2 "
            f"{_money(halves.get('2025_H2'))} ({_signed_pct(halves.get('h2_2025_vs_h2_2024_pct'))} YoY).",
            f"Q4 share of annual revenue: {_pct(halves.get('q4_share_2024_pct'))} (2024) vs "
            f"{_pct(halves.get('q4_share_2025_pct'))} (2025).",
            f"Blended AOV {_money2(revenue.get('aov_usd'))}; return + refund rate "
            f"{_pct(revenue.get('return_refund_rate_pct'))} "
            f"({_int(revenue.get('returned_orders'))} returned, "
            f"{_int(revenue.get('refunded_orders'))} refunded; cancelled "
            f"{_int(revenue.get('cancelled_orders'))} and pending "
            f"{_int(revenue.get('pending_orders'))} excluded).",
            f"Bulk orders (>=20 units): {_int(revenue.get('bulk_orders'))} completed orders, "
            f"{_money(revenue.get('bulk_revenue_usd'))} = "
            f"{_pct(revenue.get('bulk_revenue_share_pct'))} of revenue; bulk AOV "
            f"{_money(revenue.get('bulk_avg_order_value'))} vs non-bulk "
            f"{_money(anomalies.get('nonbulk_aov_usd'))}.",
        ]),
        _chart(
            "revenue_annual",
            "Annual net revenue (USD)",
            "bar",
            [row["year"] for row in annual_rows],
            [{"name": "Net revenue", "values": [row["revenue_usd"] for row in annual_rows]}],
            "usd",
        ),
        _chart(
            "revenue_monthly",
            "Monthly net revenue (USD)",
            "line",
            [row.get("month") for row in monthly],
            [{"name": "Net revenue", "values": [row.get("revenue_usd") for row in monthly]}],
            "usd",
        ),
    ]
    by_year_month = {row.get("month"): row for row in monthly}
    years_24_25 = any(m.startswith("2024") for m in by_year_month) and any(
        m.startswith("2025") for m in by_year_month
    )
    if years_24_25:
        monthly_rows = []
        for index in range(1, 13):
            month = f"{index:02d}"
            r24 = by_year_month.get(f"2024-{month}") or {}
            r25 = by_year_month.get(f"2025-{month}") or {}
            monthly_rows.append({
                "month": month,
                "revenue_2024_usd": r24.get("revenue_usd"),
                "orders_2024": r24.get("orders"),
                "revenue_2025_usd": r25.get("revenue_usd"),
                "orders_2025": r25.get("orders"),
            })
        rev_blocks.append(_table(
            "revenue.monthly",
            "Monthly net revenue and completed orders (2024 vs 2025)",
            [
                {"key": "month", "label": "Month", "fmt": "text"},
                {"key": "revenue_2024_usd", "label": "2024 revenue", "fmt": "usd0"},
                {"key": "orders_2024", "label": "2024 orders", "fmt": "int"},
                {"key": "revenue_2025_usd", "label": "2025 revenue", "fmt": "usd0"},
                {"key": "orders_2025", "label": "2025 orders", "fmt": "int"},
            ],
            monthly_rows,
        ))
    else:
        rev_blocks.append(_table(
            "revenue.monthly",
            "Monthly net revenue and completed orders",
            [
                {"key": "month", "label": "Month", "fmt": "text"},
                {"key": "revenue_usd", "label": "Net revenue", "fmt": "usd0"},
                {"key": "orders", "label": "Orders", "fmt": "int"},
                {"key": "aov_usd", "label": "AOV", "fmt": "usd2"},
            ],
            [
                {
                    "month": row.get("month"),
                    "revenue_usd": row.get("revenue_usd"),
                    "orders": row.get("orders"),
                    "aov_usd": row.get("aov"),
                }
                for row in monthly
            ],
        ))
    if top_months:
        top_text = ", ".join(f"{item.get('month')} ({_money(item.get('revenue_usd'))})" for item in top_months)
        rev_blocks.insert(3, _p(f"Top revenue months: {top_text}."))
    sections.append({
        "id": "revenue",
        "number": "2",
        "title": "Revenue Performance",
        "blocks": rev_blocks,
    })

    # 3. Marketing efficiency & channel economics
    me_rows = []
    for year in ("2023", "2024", "2025"):
        item = marketing.get(year)
        if isinstance(item, dict):
            me_rows.append({"year": year, **item})
    ch_annual = channels.get("annual") or {}
    cohort = channels.get("cohort_2024") or []
    paid_ratios = [
        (row.get("channel"), row.get("ltv_cac_ratio"), row.get("payback_month"))
        for row in cohort
        if isinstance(row.get("ltv_cac_ratio"), (int, float)) and row.get("cac_usd") is not None
    ]
    ch_blocks: list[dict[str, Any]] = [
        _table(
            "channels.efficiency",
            "Spend vs revenue trend",
            [
                {"key": "year", "label": "Year", "fmt": "text"},
                {"key": "spend_usd", "label": "Marketing spend", "fmt": "usd0"},
                {"key": "revenue_usd", "label": "Net revenue", "fmt": "usd0"},
                {"key": "spend_pct_of_revenue", "label": "Spend % of revenue", "fmt": "pct"},
                {"key": "revenue_per_spend_dollar", "label": "Revenue per $1 spend", "fmt": "num2"},
            ],
            me_rows,
        ),
        _bullets([
            f"H2 2025 marketing spend rose {_pct(marketing.get('h2_spend_growth_2025_vs_2024_pct'))} YoY "
            f"({_money(marketing.get('h2_spend_2024_usd'))} -> {_money(marketing.get('h2_spend_2025_usd'))}) "
            f"while H2 revenue grew {_pct(marketing.get('h2_revenue_growth_2025_vs_2024_pct'))}.",
            f"Blended CAC: {_money2((ch_annual.get('2024') or {}).get('blended_cac_usd'))} (2024) -> "
            f"{_money2((ch_annual.get('2025') or {}).get('blended_cac_usd'))} (2025); "
            f"adjusted 2025 blended CAC {_money2(anomalies.get('adjusted_2025_blended_cac_usd'))}.",
            f"Reported 2025 spend grew {_pct(anomalies.get('spend_growth_2025_reported_pct'))} YoY; "
            f"excluding the TikTok anomaly it grew {_pct(anomalies.get('spend_growth_2025_ex_anomaly_pct'))}.",
            f"Total new customers: {_int((ch_annual.get('2023') or {}).get('total_new_customers'))} (2023), "
            f"{_int((ch_annual.get('2024') or {}).get('total_new_customers'))} (2024), "
            f"{_int((ch_annual.get('2025') or {}).get('total_new_customers'))} (2025).",
        ]),
        _chart(
            "channels_spend_revenue",
            "Marketing spend vs net revenue",
            "bar",
            [row["year"] for row in me_rows],
            [
                {"name": "Marketing spend", "values": [row.get("spend_usd") for row in me_rows]},
                {"name": "Net revenue", "values": [row.get("revenue_usd") for row in me_rows]},
            ],
            "usd",
        ),
    ]
    if paid_ratios:
        best = max(paid_ratios, key=lambda item: item[1])
        worst = min(paid_ratios, key=lambda item: item[1])
        best_payback = "no payback within 12 months" if best[2] is None else f"payback {best[2]} mo"
        worst_payback = "no payback within 12 months" if worst[2] is None else f"payback {worst[2]} mo"
        ch_blocks.insert(1, _bullets([
            f"Channel economics split widely: {best[0]} is strongest "
            f"(LTV / CAC {_num2(best[1])}, {best_payback}) while {worst[0]} is weakest "
            f"(LTV / CAC {_num2(worst[1])}, {worst_payback}).",
        ]))
    ch_blocks.append(_table(
        "channels.cohort_2024",
        "2024 acquisition cohorts - 12-month LTV",
        [
            {"key": "channel", "label": "Channel", "fmt": "text"},
            {"key": "spend_usd", "label": "2024 spend", "fmt": "usd0"},
            {"key": "new_customers", "label": "New customers", "fmt": "int"},
            {"key": "cac_usd", "label": "CAC", "fmt": "usd2", "null_text": "- (owned)"},
            {"key": "ltv12_usd", "label": "LTV12", "fmt": "usd2"},
            {"key": "ltv_cac_ratio", "label": "LTV / CAC", "fmt": "ratio"},
            {"key": "payback_month", "label": "Payback", "fmt": "payback", "null_text": "-"},
        ],
        _pick_rows(
            cohort, "channel", "spend_usd", "new_customers", "cac_usd",
            "ltv12_usd", "ltv_cac_ratio", "payback_month",
        ),
    ))
    ratio_points = [
        (row.get("channel"), row.get("ltv_cac_ratio"))
        for row in cohort
        if isinstance(row.get("ltv_cac_ratio"), (int, float))
    ]
    if ratio_points:
        ch_blocks.append(_chart(
            "channels_ltv_cac",
            "2024 cohort LTV / CAC by channel",
            "bar",
            [name for name, _ in ratio_points],
            [{"name": "LTV / CAC", "values": [value for _, value in ratio_points]}],
            "ratio",
        ))
    rows24 = {row.get("channel"): row for row in ((ch_annual.get("2024") or {}).get("rows") or [])}
    rows25 = {row.get("channel"): row for row in ((ch_annual.get("2025") or {}).get("rows") or [])}
    cac_rows = []
    ordered_channels = [c for c in _PAID_ORDER if c in rows25] + [
        c for c in rows25 if c not in _PAID_ORDER
    ]
    for channel in ordered_channels:
        r24, r25 = rows24.get(channel) or {}, rows25.get(channel) or {}
        c24, c25 = r24.get("cac_usd"), r25.get("cac_usd")
        if c24 is None or c25 is None:
            continue
        change = round((c25 / c24 - 1) * 100, 1) if c24 else None
        cac_rows.append({
            "channel": channel,
            "cac_2024_usd": c24,
            "spend_2025_usd": r25.get("spend_usd"),
            "new_customers_2025": r25.get("new_customers"),
            "cac_2025_usd": c25,
            "cac_change_pct": change,
        })
    ch_blocks.append(_table(
        "channels.cac_2025",
        "2025 CAC by channel",
        [
            {"key": "channel", "label": "Channel", "fmt": "text"},
            {"key": "cac_2024_usd", "label": "2024 CAC", "fmt": "usd2"},
            {"key": "spend_2025_usd", "label": "2025 spend", "fmt": "usd0"},
            {"key": "new_customers_2025", "label": "2025 new customers", "fmt": "int"},
            {"key": "cac_2025_usd", "label": "2025 CAC", "fmt": "usd2"},
            {"key": "cac_change_pct", "label": "CAC change", "fmt": "pct"},
        ],
        cac_rows,
    ))
    sections.append({
        "id": "channels",
        "number": "3",
        "title": "Marketing Efficiency & Channel Economics",
        "blocks": ch_blocks,
    })

    # 4. Retention, cohorts and churn
    quarterly = retention.get("quarterly_cohorts") or []
    overall = retention.get("overall_2024") or {}
    cohort_table_rows = [
        {
            "cohort": row.get("cohort"),
            "size": row.get("size"),
            "M1": row.get("M1"),
            "M3": row.get("M3"),
            "M6": row.get("M6"),
            "M12": row.get("M12"),
        }
        for row in quarterly
    ]
    if overall:
        cohort_table_rows.append({
            "cohort": "2024 overall",
            "size": overall.get("cohort_size"),
            "M1": overall.get("M1"),
            "M3": overall.get("M3"),
            "M6": overall.get("M6"),
            "M12": overall.get("M12"),
        })
    ret_blocks: list[dict[str, Any]] = [
        _table(
            "retention.quarterly_cohorts",
            "2024 first-order cohorts by quarter",
            [
                {"key": "cohort", "label": "Cohort", "fmt": "text"},
                {"key": "size", "label": "Customers", "fmt": "int"},
                {"key": "M1", "label": "M1", "fmt": "pct"},
                {"key": "M3", "label": "M3", "fmt": "pct"},
                {"key": "M6", "label": "M6", "fmt": "pct"},
                {"key": "M12", "label": "M12", "fmt": "pct"},
            ],
            cohort_table_rows,
        ),
        _bullets([
            f"Month-1 repeat rate {_pct(overall.get('M1'))} declines to {_pct(overall.get('M12'))} by month 12.",
            f"{_pct(retention.get('repeat_rate_12m_pct'))} of the 2024 cohort placed a second completed "
            "order within 12 months (cumulative).",
            f"Churn: {_pct(retention.get('churn_rate_pct'))} of the "
            f"{_int(retention.get('churn_cohort_size'))} customers in the 2024 H1 cohort had no completed "
            f"order on/after 2025-07-04 ({retention.get('churn_definition', '')}).",
        ]),
    ]
    if quarterly:
        ret_blocks.append(_chart(
            "retention_cohorts",
            "Retention by 2024 first-order cohort",
            "bar",
            ["M1", "M3", "M6", "M12"],
            [
                {
                    "name": str(row.get("cohort")),
                    "values": [row.get("M1"), row.get("M3"), row.get("M6"), row.get("M12")],
                }
                for row in quarterly
            ],
            "pct",
        ))
    churn_rows = _pick_rows(retention.get("churn_by_channel"), "channel", "customers", "churn_pct")
    ret_blocks.append(_table(
        "retention.churn_by_channel",
        "Churn by acquisition channel (2024 H1 cohort)",
        [
            {"key": "channel", "label": "Channel", "fmt": "text"},
            {"key": "customers", "label": "Customers", "fmt": "int"},
            {"key": "churn_pct", "label": "Churn rate", "fmt": "pct"},
        ],
        churn_rows,
    ))
    sections.append({
        "id": "retention",
        "number": "4",
        "title": "Retention, Cohorts & Churn",
        "blocks": ret_blocks,
    })

    # 5. Products
    categories = products.get("categories") or []
    lighting = products.get("lighting_vs_others") or {}
    prod_blocks: list[dict[str, Any]] = [
        _table(
            "products.top_products",
            "Top products",
            [
                {"key": "product_id", "label": "ID", "fmt": "text"},
                {"key": "product_name", "label": "Product", "fmt": "text"},
                {"key": "category", "label": "Category", "fmt": "text"},
                {"key": "revenue_usd", "label": "Revenue", "fmt": "usd0"},
                {"key": "units", "label": "Units", "fmt": "int"},
                {"key": "margin_pct", "label": "Margin", "fmt": "pct"},
            ],
            _pick_rows(
                products.get("top_products"), "product_id", "product_name",
                "category", "revenue_usd", "units", "margin_pct",
            ),
        ),
        _table(
            "products.categories",
            "Category performance",
            [
                {"key": "category", "label": "Category", "fmt": "text"},
                {"key": "units_sold", "label": "Units sold", "fmt": "int"},
                {"key": "revenue_usd", "label": "Revenue", "fmt": "usd0"},
                {"key": "revenue_share_pct", "label": "Revenue share", "fmt": "pct"},
                {"key": "gross_margin_pct", "label": "Gross margin", "fmt": "pct"},
                {"key": "return_rate_pct", "label": "Return rate", "fmt": "pct"},
                {"key": "tickets_per_1k_orders", "label": "Tickets / 1k orders", "fmt": "num1"},
            ],
            _pick_rows(
                categories, "category", "units_sold", "revenue_usd",
                "revenue_share_pct", "gross_margin_pct", "return_rate_pct",
                "tickets_per_1k_orders",
            ),
        ),
        _chart(
            "products_category_revenue",
            "Revenue by product category (USD)",
            "bar",
            [row.get("category") for row in categories],
            [{"name": "Revenue", "values": [row.get("revenue_usd") for row in categories]}],
            "usd",
        ),
        _bullets([
            f"Lighting gross margin {_pct(lighting.get('lighting_margin_pct'))}; return rate "
            f"{_pct(lighting.get('lighting_return_rate_pct'))} vs "
            f"{_pct(lighting.get('other_categories_avg_return_rate_pct'))} for other categories; "
            f"tickets per 1k orders {_num1(lighting.get('lighting_tickets_per_1k_orders'))} vs "
            f"{_num1(lighting.get('other_categories_avg_tickets_per_1k_orders'))}.",
            f"{_pct(products.get('new_2025_launch_revenue_share_pct'))} of total product revenue came "
            "from 2025 launches.",
        ]),
        _table(
            "products.bottom_margin_products",
            "Bottom margin products",
            [
                {"key": "product_id", "label": "ID", "fmt": "text"},
                {"key": "product_name", "label": "Product", "fmt": "text"},
                {"key": "category", "label": "Category", "fmt": "text"},
                {"key": "units", "label": "Units", "fmt": "int"},
                {"key": "margin_pct", "label": "Margin", "fmt": "pct"},
            ],
            _pick_rows(
                products.get("bottom_margin_products"),
                "product_id", "product_name", "category", "units", "margin_pct",
            ),
        ),
    ]
    sections.append({
        "id": "products",
        "number": "5",
        "title": "Products",
        "blocks": prod_blocks,
    })

    # 6. Discounts
    buckets = discounts.get("buckets") or []
    disc_blocks: list[dict[str, Any]] = [
        _bullets([
            f"Effective discount {_pct(discounts.get('effective_discount_pct'))} across completed items; "
            f"{_pct(discounts.get('discounted_item_share_pct'))} of items are discounted and carry "
            f"{_pct(discounts.get('discounted_revenue_share_pct'))} of revenue.",
            f"{_pct(discounts.get('promo_order_share_pct'))} of orders carry a promo. Promo AOV "
            f"{_money2(discounts.get('promo_orders_aov_usd'))} vs non-promo "
            f"{_money2(discounts.get('nonpromo_orders_aov_usd'))} "
            f"(basis: {discounts.get('promo_aov_basis', 'completed orders excluding bulk orders (>=20 units)')}).",
            f"Promo margin {_pct(discounts.get('promo_margin_pct'))} vs non-promo "
            f"{_pct(discounts.get('nonpromo_margin_pct'))}.",
        ]),
        _table(
            "discounts.buckets",
            "Discount buckets",
            [
                {"key": "bucket", "label": "Bucket", "fmt": "text"},
                {"key": "items", "label": "Items", "fmt": "int"},
                {"key": "revenue_usd", "label": "Revenue", "fmt": "usd0"},
                {"key": "revenue_share_pct", "label": "Revenue share", "fmt": "pct"},
                {"key": "gross_margin_pct", "label": "Gross margin", "fmt": "pct"},
            ],
            _pick_rows(
                buckets, "bucket", "items", "revenue_usd",
                "revenue_share_pct", "gross_margin_pct",
            ),
        ),
        _chart(
            "discounts_bucket_share",
            "Revenue share by discount bucket",
            "bar",
            [row.get("bucket") for row in buckets],
            [{"name": "Revenue share", "values": [row.get("revenue_share_pct") for row in buckets]}],
            "pct",
        ),
        _table(
            "discounts.top_promo_codes",
            "Top promo codes",
            [
                {"key": "code", "label": "Code", "fmt": "text"},
                {"key": "orders", "label": "Orders", "fmt": "int"},
            ],
            _pick_rows(discounts.get("top_promo_codes"), "code", "orders"),
        ),
    ]
    sections.append({
        "id": "discounts",
        "number": "6",
        "title": "Discounts",
        "blocks": disc_blocks,
    })

    # 7. Support tickets
    issue_mix = support.get("issue_mix") or []
    priority_mix = support.get("priority_mix") or {}
    sup_blocks: list[dict[str, Any]] = [
        _bullets([
            f"{_int(support.get('tickets'))} tickets "
            f"({_int(support.get('valid_created_at'))} with valid created_at); "
            f"{_num1(support.get('tickets_per_1k_orders'))} tickets per 1,000 orders "
            f"(2024: {_num1(support.get('tickets_per_1k_2024'))}, 2025: {_num1(support.get('tickets_per_1k_2025'))}).",
            f"Avg first response {_num1(support.get('avg_first_response_h'))} h; avg resolution "
            f"{_num1(support.get('avg_resolution_h'))} h; CSAT {_num2(support.get('csat_avg'))} "
            f"(response rate {_pct(support.get('csat_response_rate_pct'))}).",
            f"Open ticket share {_pct(support.get('open_ticket_share_pct'))}; SLA breach rate "
            f"{_pct(support.get('sla_breach_rate_pct'))}.",
        ]),
        _table(
            "support.issue_mix",
            "Issue mix",
            [
                {"key": "issue", "label": "Issue", "fmt": "text"},
                {"key": "count", "label": "Count", "fmt": "int"},
                {"key": "share_pct", "label": "Share", "fmt": "pct"},
            ],
            _pick_rows(issue_mix, "issue", "count", "share_pct"),
        ),
        _chart(
            "support_issue_mix",
            "Support tickets by issue",
            "bar",
            [row.get("issue") for row in issue_mix],
            [{"name": "Tickets", "values": [row.get("count") for row in issue_mix]}],
            "count",
        ),
        _table(
            "support.priority_mix",
            "Priority mix",
            [
                {"key": "priority", "label": "Priority", "fmt": "text"},
                {"key": "share_pct", "label": "Share", "fmt": "pct"},
            ],
            [{"priority": key, "share_pct": value} for key, value in priority_mix.items()],
        ),
    ]
    sections.append({
        "id": "support",
        "number": "7",
        "title": "Support Tickets",
        "blocks": sup_blocks,
    })

    # 8. Anomalies
    returns_by_year = anomalies.get("return_refund_rate_by_year_pct") or {}
    an_blocks: list[dict[str, Any]] = [
        _p("Anomalies and efficiency diagnostics."),
        _bullets([
            f"TikTok Nov 2025 spend {_money(anomalies.get('tiktok_nov_2025_spend_usd'))} vs "
            f"May-Oct 2025 median {_money(anomalies.get('tiktok_may_oct_2025_median_usd'))} "
            f"({anomalies.get('tiktok_nov_ratio_vs_median')}x). TikTok 2025 total spend "
            f"{_money(anomalies.get('tiktok_2025_total_spend_usd'))}; excess over normal "
            f"{_money(anomalies.get('tiktok_2025_excess_if_nov_normal'))}; "
            f"{_pct(anomalies.get('tiktok_share_of_2025_spend_pct'))} of 2025 spend.",
            f"TikTok adjusted 2025 spend {_money(anomalies.get('tiktok_adjusted_2025_spend_usd'))} "
            f"and adjusted 2025 CAC {_money2(anomalies.get('tiktok_adjusted_2025_cac_usd'))}; "
            f"adjusted 2025 blended CAC {_money2(anomalies.get('adjusted_2025_blended_cac_usd'))}.",
            f"Bulk orders: {_int(anomalies.get('bulk_orders_completed'))} completed, "
            f"{_money(anomalies.get('bulk_revenue_usd'))} = "
            f"{_pct(anomalies.get('bulk_revenue_share_pct'))} of revenue; bulk AOV "
            f"{_money(anomalies.get('bulk_aov_usd'))} vs non-bulk "
            f"{_money(anomalies.get('nonbulk_aov_usd'))}.",
        ]),
        _table(
            "anomalies.return_refund_by_year",
            "Return / refund rate by year",
            [
                {"key": "year", "label": "Year", "fmt": "text"},
                {"key": "rate_pct", "label": "Return / refund rate", "fmt": "pct"},
            ],
            [
                {"year": str(year), "rate_pct": rate}
                for year, rate in sorted(returns_by_year.items())
            ],
        ),
        _table(
            "anomalies.marketing_efficiency",
            "Marketing efficiency by year",
            [
                {"key": "year", "label": "Year", "fmt": "text"},
                {"key": "spend_usd", "label": "Spend", "fmt": "usd0"},
                {"key": "revenue_usd", "label": "Revenue", "fmt": "usd0"},
                {"key": "spend_pct_of_revenue", "label": "Spend % of revenue", "fmt": "pct"},
                {"key": "revenue_per_spend_dollar", "label": "Revenue per $1 spend", "fmt": "num2"},
            ],
            me_rows,
        ),
        _chart(
            "anomalies_spend_ratio",
            "Marketing spend as % of revenue",
            "bar",
            [row["year"] for row in me_rows],
            [{"name": "Spend % of revenue", "values": [row.get("spend_pct_of_revenue") for row in me_rows]}],
            "pct",
        ),
    ]
    detector_report = anomalies.get("detector_report") or {}
    if detector_report:
        detector_summary = detector_report.get("summary") or {}
        spend_anomalies = detector_report.get("spend_anomalies") or []
        revenue_outliers = detector_report.get("revenue_outliers") or []
        order_outliers = detector_report.get("order_outliers") or []
        detector_bullets = [
            f"Anomaly detectors ({', '.join(detector_report.get('detectors') or [])}): "
            f"{detector_summary.get('spend_anomalies', 0)} spend anomalies, "
            f"{detector_summary.get('revenue_outliers', 0)} revenue outliers, "
            f"{detector_summary.get('order_outliers', 0)} order outliers across "
            f"{detector_summary.get('channels_checked', 0)} channels / "
            f"{detector_summary.get('months_checked', 0)} months."
        ]
        if spend_anomalies:
            top = spend_anomalies[0]
            detector_bullets.append(
                f"Top spend anomaly: {top.get('channel')} {top.get('month')} at "
                f"{_money(top.get('value'))} ({top.get('direction')}; flagged by "
                f"{', '.join(top.get('methods') or [])}; robust z {_num1(top.get('robust_z'))}, "
                f"STL residual z {_num1(top.get('stl_residual_z'))})."
            )
        an_blocks.append(_bullets(detector_bullets))
        if spend_anomalies:
            an_blocks.append(_table(
                "anomalies.spend_spikes",
                "Detected spend anomalies (robust z / IQR / STL residual)",
                [
                    {"key": "channel", "label": "Channel", "fmt": "text"},
                    {"key": "month", "label": "Month", "fmt": "text"},
                    {"key": "value", "label": "Spend", "fmt": "usd0"},
                    {"key": "direction", "label": "Direction", "fmt": "text"},
                    {"key": "detectors", "label": "Detectors", "fmt": "text"},
                    {"key": "robust_z", "label": "Robust z", "fmt": "num2"},
                    {"key": "stl_residual_z", "label": "STL residual z", "fmt": "num2"},
                ],
                [
                    {
                        "channel": item.get("channel"),
                        "month": item.get("month"),
                        "value": item.get("value"),
                        "direction": str(item.get("direction", "")).title(),
                        "detectors": ", ".join(item.get("methods") or []),
                        "robust_z": item.get("robust_z"),
                        "stl_residual_z": item.get("stl_residual_z"),
                    }
                    for item in spend_anomalies[:10]
                ],
            ))
        series_rows = [
            {
                "kind": "Revenue",
                "month": item.get("label"),
                "value": item.get("value"),
                "direction": str(item.get("direction", "")).title(),
                "detectors": ", ".join(item.get("methods") or []),
                "robust_z": item.get("robust_z"),
                "stl_residual_z": item.get("stl_residual_z"),
            }
            for item in revenue_outliers
        ] + [
            {
                "kind": "Orders",
                "month": item.get("label"),
                "value": item.get("value"),
                "direction": str(item.get("direction", "")).title(),
                "detectors": ", ".join(item.get("methods") or []),
                "robust_z": item.get("robust_z"),
                "stl_residual_z": item.get("stl_residual_z"),
            }
            for item in order_outliers
        ]
        if series_rows:
            an_blocks.append(_table(
                "anomalies.series_outliers",
                "Detected revenue / order outliers",
                [
                    {"key": "kind", "label": "Series", "fmt": "text"},
                    {"key": "month", "label": "Month", "fmt": "text"},
                    {"key": "value", "label": "Value", "fmt": "num1"},
                    {"key": "direction", "label": "Direction", "fmt": "text"},
                    {"key": "detectors", "label": "Detectors", "fmt": "text"},
                    {"key": "robust_z", "label": "Robust z", "fmt": "num2"},
                    {"key": "stl_residual_z", "label": "STL residual z", "fmt": "num2"},
                ],
                series_rows,
            ))
    sections.append({
        "id": "anomalies",
        "number": "8",
        "title": "Anomalies",
        "blocks": an_blocks,
    })

    # 9. Forecast
    acceptance = forecast.get("acceptance_range_usd") or [None, None]
    forecast_rows = [
        {"metric": "Q1 2025 actual", "value_usd": forecast.get("q1_2025_actual_usd")},
        {"metric": "Q4 2024 actual", "value_usd": forecast.get("q4_2024_actual_usd")},
        {"metric": "Q4 2025 actual", "value_usd": forecast.get("q4_2025_actual_usd")},
        {"metric": "Q1 2026 reference", "value_usd": forecast.get("q1_2026_reference_usd")},
        {"metric": "Q1 2026 simple YoY", "value_usd": forecast.get("q1_2026_simple_yoy_usd")},
        {"metric": "Acceptance range low", "value_usd": acceptance[0] if len(acceptance) > 0 else None},
        {"metric": "Acceptance range high", "value_usd": acceptance[1] if len(acceptance) > 1 else None},
    ]
    fc_blocks: list[dict[str, Any]] = [
        _table(
            "forecast.values",
            "Forecast values (USD)",
            [
                {"key": "metric", "label": "Metric", "fmt": "text"},
                {"key": "value_usd", "label": "Value", "fmt": "usd0"},
            ],
            forecast_rows,
        ),
        _bullets([
            f"Reference forecast for Q1 2026 is {_money(forecast.get('q1_2026_reference_usd'))}, "
            f"{_signed_pct((forecast.get('q1_2026_reference_usd') / forecast.get('q1_2025_actual_usd') - 1) * 100) if forecast.get('q1_2025_actual_usd') else '-'} "
            f"vs the Q1 2025 actual of {_money(forecast.get('q1_2025_actual_usd'))}.",
            f"Simple full-year YoY puts Q1 2026 at {_money(forecast.get('q1_2026_simple_yoy_usd'))}, "
            f"{_pct((forecast.get('q1_2026_simple_yoy_usd') / forecast.get('q1_2026_reference_usd') - 1) * 100) if forecast.get('q1_2026_reference_usd') else '-'} "
            "above the reference; the acceptance range anchors the number used for planning.",
            f"Acceptance range: {_money(acceptance[0] if len(acceptance) > 0 else None)} - "
            f"{_money(acceptance[1] if len(acceptance) > 1 else None)}.",
        ]),
        _chart(
            "forecast_q1",
            "Q1 2026 forecast vs historical reference",
            "bar",
            ["Q1 2025 actual", "Q1 2026 reference", "Q1 2026 simple YoY"],
            [{
                "name": "USD",
                "values": [
                    forecast.get("q1_2025_actual_usd"),
                    forecast.get("q1_2026_reference_usd"),
                    forecast.get("q1_2026_simple_yoy_usd"),
                ],
            }],
            "usd",
        ),
    ]

    timeseries = forecast.get("timeseries") or {}
    ts_methods = timeseries.get("methods") or {}
    ts_backtest = timeseries.get("backtest") or {}
    ts_backtest_metrics = ts_backtest.get("metrics") or {}
    ts_selected = timeseries.get("selected") or {}
    ts_interval = timeseries.get("prediction_interval") or {}
    if ts_methods:
        reference_value = forecast.get("q1_2026_reference_usd")
        baseline_rows: list[dict[str, Any]] = []
        baseline_labels: list[str] = []
        baseline_values: list[Any] = []
        for key in ("seasonal_naive", "ets", "linear_trend_seasonality"):
            item = ts_methods.get(key)
            if not isinstance(item, dict):
                continue
            value = item.get("forecast_usd")
            bt = ts_backtest_metrics.get(key) or {}
            baseline_rows.append({
                "method": item.get("label") or key,
                "forecast_usd": value,
                "vs_reference_pct": (
                    (value / reference_value - 1) * 100
                    if isinstance(value, (int, float))
                    and isinstance(reference_value, (int, float))
                    and reference_value
                    else None
                ),
                "wape_pct": bt.get("wape_pct"),
                "mape_pct": bt.get("mape_pct"),
            })
            baseline_labels.append(str(item.get("label") or key))
            baseline_values.append(value)
        if baseline_rows:
            fc_blocks.append(_table(
                "forecast.baselines",
                "Time-series baselines (Q1 2026)",
                [
                    {"key": "method", "label": "Method", "fmt": "text"},
                    {"key": "forecast_usd", "label": "Q1 2026 forecast", "fmt": "usd0"},
                    {"key": "vs_reference_pct", "label": "vs reference", "fmt": "pct"},
                    {"key": "wape_pct", "label": "Backtest WAPE", "fmt": "pct"},
                    {"key": "mape_pct", "label": "Backtest MAPE", "fmt": "pct"},
                ],
                baseline_rows,
            ))
            fc_blocks.append(_chart(
                "forecast_baselines",
                "Q1 2026 baseline forecasts vs reference",
                "bar",
                baseline_labels + ["Q1 2026 reference"],
                [{"name": "Q1 2026 revenue", "values": baseline_values + [reference_value]}],
                "usd",
            ))
        interval_rows: list[dict[str, Any]] = []
        for level in ts_interval.get("levels") or []:
            if not isinstance(level, dict):
                continue
            low, high = level.get("lower_usd"), level.get("upper_usd")
            level_pct = level.get("level_pct")
            interval_rows.append({
                "interval": (
                    f"{float(level_pct):.0f}% prediction interval"
                    if isinstance(level_pct, (int, float))
                    else "Prediction interval"
                ),
                "lower_usd": low,
                "upper_usd": high,
                "width_usd": (
                    round(high - low, 2)
                    if isinstance(low, (int, float)) and isinstance(high, (int, float))
                    else None
                ),
            })
        if interval_rows:
            fc_blocks.append(_table(
                "forecast.intervals",
                "Prediction intervals (selected baseline)",
                [
                    {"key": "interval", "label": "Interval", "fmt": "text"},
                    {"key": "lower_usd", "label": "Q1 2026 low", "fmt": "usd0"},
                    {"key": "upper_usd", "label": "Q1 2026 high", "fmt": "usd0"},
                    {"key": "width_usd", "label": "Width", "fmt": "usd0"},
                ],
                interval_rows,
            ))
        backtest_bits = [
            f"{row['method']} {_pct(row.get('wape_pct'))} / {_pct(row.get('mape_pct'))}"
            for row in baseline_rows
            if row.get("wape_pct") is not None or row.get("mape_pct") is not None
        ]
        extra_bullets: list[str] = []
        if backtest_bits:
            extra_bullets.append(
                f"Rolling one-step backtest ({ts_backtest.get('folds')} folds) WAPE / MAPE: "
                + "; ".join(backtest_bits) + "."
            )
        if ts_selected:
            interval_text = ", ".join(
                f"{row['interval'].split(' ')[0]} {_money(row.get('lower_usd'))} - {_money(row.get('upper_usd'))}"
                for row in interval_rows
            )
            extra_bullets.append(
                f"Selected by lowest backtest WAPE: {ts_selected.get('label')} at "
                f"{_money(ts_selected.get('forecast_usd'))} for Q1 2026"
                + (f"; {interval_text}." if interval_text else ".")
            )
        if extra_bullets:
            fc_blocks.append(_bullets(extra_bullets))
        if ts_interval.get("methodology"):
            fc_blocks.append(_p(f"Prediction interval method: {ts_interval['methodology']}."))

    if forecast.get("method"):
        method_text = re.sub(
            r"\b\d{7,}(?:\.\d+)?\b",
            lambda match: _money(float(match.group(0))),
            str(forecast.get("method")),
        )
        fc_blocks.append(_p(f"Method: {method_text}"))
    sections.append({
        "id": "forecast",
        "number": "9",
        "title": "Forecast",
        "blocks": fc_blocks,
    })

    tables = [item for item in dataset.get("tables") or [] if isinstance(item, dict)]
    report_dataset = dict(dataset)
    report_dataset.setdefault("table_count", len(tables))
    report_dataset["tables"] = [
        {"name": item.get("name"), "rows": item.get("rows")} for item in tables
    ]
    return {
        "schema_version": 1,
        "title": title,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        # Canonical structured keys stay at the top level so the report JSON is
        # itself the document the eval harness grades.
        "dataset": report_dataset,
        "meta": meta,
        "dq": dq,
        "metrics": metrics,
        "ruleset": {
            "name": meta.get("ruleset"),
            "version": meta.get("version"),
            "rules_hash": meta.get("rules_hash"),
            "dq_version": meta.get("dq_version"),
        },
        "sections": sections,
    }


# ---------------------------------------------------------------------------
# Markdown + SVG export
# ---------------------------------------------------------------------------

def iter_charts(report: dict[str, Any]):
    for section in report.get("sections") or []:
        for block in section.get("blocks") or []:
            if block.get("type") == "chart":
                yield block


def _md_cell(value: str) -> str:
    return str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def render_markdown(
    report: dict[str, Any],
    chart_paths: dict[str, str] | None = None,
) -> str:
    """Render the structured report to Markdown (charts linked as images)."""
    chart_paths = chart_paths or {}
    lines: list[str] = [f"# {report.get('title', REPORT_TITLE)}", ""]
    dataset = report.get("dataset") or {}
    ruleset = report.get("ruleset") or {}
    meta_bits = []
    if dataset.get("table_count"):
        meta_bits.append(f"Tables: {dataset['table_count']}")
    if dataset.get("hash"):
        meta_bits.append(f"Dataset hash: `{dataset['hash']}`")
    if ruleset.get("version"):
        meta_bits.append(f"Ruleset: `{ruleset['version']}`")
    if report.get("generated_at"):
        meta_bits.append(f"Generated: {report['generated_at']}")
    if meta_bits:
        lines.extend(["> " + " | ".join(meta_bits), ""])
    lines.extend(["---", ""])

    for section in report.get("sections") or []:
        lines.extend([f"## {section.get('number')}. {section.get('title')}", ""])
        for block in section.get("blocks") or []:
            kind = block.get("type")
            if kind == "paragraph":
                lines.extend([str(block.get("text", "")), ""])
            elif kind == "bullets":
                lines.extend([f"- {item}" for item in block.get("items") or []])
                lines.append("")
            elif kind == "table":
                if block.get("title"):
                    lines.extend([f"### {block['title']}", ""])
                columns = block.get("columns") or []
                lines.append("| " + " | ".join(_md_cell(col.get("label", "")) for col in columns) + " |")
                lines.append("|" + "|".join("---" for _ in columns) + "|")
                for row in block.get("rows") or []:
                    formatted = []
                    for col in columns:
                        value = row.get(col.get("key"))
                        override = row.get("_fmt") if col.get("key") == "count" else None
                        formatted.append(_md_cell(format_cell(value, col, override)))
                    lines.append("| " + " | ".join(formatted) + " |")
                lines.append("")
            elif kind == "chart":
                chart_id = block.get("id")
                path = chart_paths.get(chart_id, f"charts/{chart_id}.svg")
                lines.extend([f"### {block.get('title', chart_id)}", "", f"![{block.get('title', chart_id)}]({path})", ""])
    return "\n".join(lines).rstrip() + "\n"


def _tick(value: float, unit: str) -> str:
    abs_value = abs(value)
    if unit == "usd":
        if abs_value >= 1_000_000:
            return f"${value / 1_000_000:.1f}M"
        if abs_value >= 1_000:
            return f"${value / 1_000:.0f}k"
        return f"${value:.0f}"
    if unit == "pct":
        return f"{value:.0f}%"
    if unit == "ratio":
        return f"{value:.1f}x"
    if abs_value >= 1_000:
        return f"{value / 1_000:.1f}k"
    return f"{value:,.0f}"


def _finite_values(chart: dict[str, Any]) -> list[float]:
    out: list[float] = []
    for series in chart.get("series") or []:
        for value in series.get("values") or []:
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                out.append(float(value))
    return out


def _chart_bounds(chart: dict[str, Any]) -> tuple[float, float]:
    values = _finite_values(chart)
    low = min(0.0, min(values)) if values else 0.0
    high = max(0.0, max(values)) if values else 1.0
    if high <= low:
        high = low + 1.0
    if high > 0:
        high = high * 1.08 if low >= 0 else high
    return low, high


def chart_svg(chart: dict[str, Any]) -> str:
    """Render a chart spec as a self-contained SVG image."""
    width, height = 720, 280
    chart_type = chart.get("chart_type", "bar")
    unit = chart.get("unit", "count")
    labels = [str(label) for label in (chart.get("labels") or [])]
    series = [
        {"name": str(item.get("name", f"Series {index + 1}")), "values": list(item.get("values") or [])}
        for index, item in enumerate(chart.get("series") or [])
    ]
    values = _finite_values(chart)
    if not labels or not series or not values:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}"><rect width="{width}" height="{height}" fill="#ffffff"/>'
            f'<text x="16" y="24" font-family="Arial,sans-serif" font-size="14" font-weight="700" '
            f'fill="#1f2937">{xml_escape(str(chart.get("title", "")))}</text>'
            '<text x="16" y="48" font-family="Arial,sans-serif" font-size="11" fill="#6b7280">No data</text></svg>'
        )
    low, high = _chart_bounds(chart)
    left, right, top, bottom = 64, 18, 50, 42
    plot_w = width - left - right
    plot_h = height - top - bottom
    count = len(labels)

    def y_of(value: float) -> float:
        return top + plot_h - ((value - low) / (high - low)) * plot_h

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<text x="{left}" y="22" font-family="Arial,sans-serif" font-size="14" font-weight="700" '
        f'fill="#1f2937">{xml_escape(str(chart.get("title", "")))}</text>',
    ]
    if len(series) > 1:
        legend_x = left
        for index, item in enumerate(series):
            color = CHART_COLORS[index % len(CHART_COLORS)]
            parts.append(
                f'<rect x="{legend_x}" y="31" width="10" height="8" fill="{color}"/>'
                f'<text x="{legend_x + 14}" y="39" font-family="Arial,sans-serif" font-size="10" '
                f'fill="#374151">{xml_escape(item["name"])}</text>'
            )
            legend_x += 18 + max(40, len(item["name"]) * 6.2)
    for tick in range(5):
        value = low + (high - low) * tick / 4
        y = y_of(value)
        parts.append(
            f'<line x1="{left}" y1="{y:.2f}" x2="{width - right}" y2="{y:.2f}" '
            f'stroke="#e5e7eb" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{left - 8}" y="{y + 4:.2f}" text-anchor="end" '
            f'font-family="Arial,sans-serif" font-size="10" fill="#6b7280">{xml_escape(_tick(value, unit))}</text>'
        )
    step = max(1, math.ceil(count / 14))
    group_w = plot_w / count
    if chart_type == "line":
        for s_index, item in enumerate(series):
            color = CHART_COLORS[s_index % len(CHART_COLORS)]
            points = []
            for index, value in enumerate(item["values"][:count]):
                if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                    x = left + (index + 0.5) * group_w
                    points.append((x, y_of(float(value))))
            if len(points) >= 2:
                joined = " ".join(f"{x:.2f},{y:.2f}" for x, y in points)
                parts.append(
                    f'<polyline points="{joined}" fill="none" stroke="{color}" stroke-width="2.2" '
                    'stroke-linejoin="round" stroke-linecap="round"/>'
                )
            for x, y in points:
                parts.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="2.2" fill="{color}"/>')
    else:
        inner = group_w * 0.78
        bar_w = max(0.8, inner / max(1, len(series)))
        base_y = y_of(low if low <= 0 <= high else 0.0)
        for s_index, item in enumerate(series):
            color = CHART_COLORS[s_index % len(CHART_COLORS)]
            for index, value in enumerate(item["values"][:count]):
                if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
                    continue
                x = left + index * group_w + (group_w - inner) / 2 + s_index * bar_w
                y = y_of(float(value))
                bar_y = min(y, base_y)
                bar_h = abs(base_y - y)
                parts.append(
                    f'<rect x="{x:.2f}" y="{bar_y:.2f}" width="{bar_w:.2f}" height="{bar_h:.2f}" fill="{color}"/>'
                )
    for index, label in enumerate(labels):
        if index % step:
            continue
        x = left + (index + 0.5) * group_w
        text = label if len(label) <= 12 else label[:11] + "."
        parts.append(
            f'<text x="{x:.2f}" y="{height - bottom + 18}" text-anchor="middle" '
            f'font-family="Arial,sans-serif" font-size="9.5" fill="#4b5563">{xml_escape(text)}</text>'
        )
    parts.append(
        f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top + plot_h}" stroke="#cbd5e1" stroke-width="1"/>'
        f'<line x1="{left}" y1="{top + plot_h}" x2="{width - right}" y2="{top + plot_h}" '
        'stroke="#cbd5e1" stroke-width="1"/>'
    )
    parts.append("</svg>")
    return "\n".join(parts)


def _export_stem(stem: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem or "analyst_report").strip("_.")
    return cleaned or "analyst_report"


def export_report(
    report: dict[str, Any],
    out_dir: str | Path,
    stem: str = "analyst_report",
) -> dict[str, Any]:
    """Write `<stem>.md`, `<stem>.pdf`, `<stem>.json` and SVG chart assets."""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    stem = _export_stem(stem)
    charts_dir_name = f"{stem}_charts"
    charts_dir = out_path / charts_dir_name
    chart_paths: dict[str, str] = {}
    chart_files: list[str] = []
    for chart in iter_charts(report):
        charts_dir.mkdir(parents=True, exist_ok=True)
        chart_file = charts_dir / f"{chart['id']}.svg"
        chart_file.write_text(chart_svg(chart), encoding="utf-8")
        chart_paths[chart["id"]] = f"{charts_dir_name}/{chart_file.name}"
        chart_files.append(str(chart_file))

    md_path = out_path / f"{stem}.md"
    md_path.write_text(render_markdown(report, chart_paths), encoding="utf-8")

    from app.core.report_pdf import render_pdf

    pdf_path = out_path / f"{stem}.pdf"
    pdf_path.write_bytes(render_pdf(report))

    json_path = out_path / f"{stem}.json"
    json_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n",
        encoding="utf-8",
    )
    return {
        "stem": stem,
        "markdown": str(md_path),
        "pdf": str(pdf_path),
        "json": str(json_path),
        "charts_dir": str(charts_dir),
        "charts": chart_files,
    }
