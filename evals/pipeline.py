"""Headless benchmark pipeline -> structured JSON for the eval grader.

Runs the same core steps as upload: read every CSV -> build multi-table job
payload -> deterministic DQ report -> deterministic metric report. No server,
database, job files or LLM calls are required, and expected/actual comparisons
are made on the structured JSON, never on rendered markdown.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from app.agents.file_processor import read_table
from app.core.dq_engine import run_dq
from app.core.metric_engine import DEFAULT_RULESET, compute_metrics
from app.core.multi_table import build_job_data

ROOT = Path(__file__).resolve().parents[1]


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
    payload: dict[str, Any],
    dq_report: dict[str, Any],
    metrics_report: dict[str, Any],
) -> dict[str, Any]:
    """Combine job schema, normalized DQ and metric values into one JSON doc."""
    values = metrics_report.get("values") or {}
    tables = [item for item in dq_report.get("tables", []) if isinstance(item, dict)]
    return {
        "dataset": {
            "tables": tables,
            "primary_table": payload.get("primary_table") or (tables[0]["name"] if tables else None),
            "relationship_count": len(payload.get("relationships") or []),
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


def run_benchmark_pipeline(
    data_dir: str | Path,
    ruleset: str = DEFAULT_RULESET,
) -> tuple[dict[str, Any], dict[str, float]]:
    """Execute the complete deterministic benchmark pipeline headlessly."""
    data_dir = Path(data_dir)
    started = time.perf_counter()
    csv_paths = sorted(data_dir.glob("*.csv"))
    if not csv_paths:
        raise FileNotFoundError(f"No CSV files found in {data_dir}")

    loaded: list[tuple[str, bytes, Any]] = []
    files: list[dict[str, Any]] = []
    for path in csv_paths:
        content = path.read_bytes()
        frame = read_table(content, path.name)
        loaded.append((path.name, content, frame))
        files.append({
            "name": path.name,
            "rows": len(frame),
            "columns": len(frame.columns),
            "sha256": hashlib.sha256(content).hexdigest()[:16],
        })
    payload = build_job_data(loaded)
    frames = {name: df for name, (_, _, df) in zip(payload["tables"].keys(), loaded)}
    parsed_at = time.perf_counter()

    dq_report = run_dq(frames, payload.get("relationships"))
    dq_at = time.perf_counter()
    metrics_report = compute_metrics(frames, ruleset)
    metrics_at = time.perf_counter()

    structured = build_structured_output(payload, dq_report, metrics_report)
    dataset_hash = hashlib.sha256(
        json.dumps([(f["name"], f["sha256"]) for f in files], sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]
    structured["dataset"]["files"] = files
    structured["dataset"]["hash"] = dataset_hash
    structured["dataset"]["table_count"] = len(files)

    timings = {
        "parse_ms": round((parsed_at - started) * 1000, 1),
        "dq_ms": round((dq_at - parsed_at) * 1000, 1),
        "metrics_ms": round((metrics_at - dq_at) * 1000, 1),
        "total_ms": round((metrics_at - started) * 1000, 1),
    }
    return structured, timings
