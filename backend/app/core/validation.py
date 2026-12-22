"""Post-cleaning validation gates run before metric computation.

Gates operate on the canonical prepared frames from ``metric_engine`` (not raw
csv rows) so they assert the invariants the metrics rely on:

1. no invalid dates remain in cleaned orders/items;
2. orphan orders are explicitly flagged and no orphan customer id appears in
   the customer-metric scope (all non-orphan customer ids are valid);
3. revenue reconciles by row counts and order components: monthly order counts
   sum to completed orders and item + shipping equals order revenue;
4. order ids are unique after deduplication;
5. valid line items have positive quantity, positive price, and in-range
   discount percentages.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.core.metric_engine import DEFAULT_RULESET, prepare_engine


class ValidationGateError(RuntimeError):
    """Raised when one or more post-cleaning validation gates fail."""

    def __init__(self, report: dict[str, Any]):
        self.report = report
        failed = [gate["id"] for gate in report.get("gates", []) if not gate.get("passed")]
        super().__init__(f"Validation gates failed: {', '.join(failed)}")


def _gate(gate_id: str, passed: bool, details: dict[str, Any]) -> dict[str, Any]:
    return {"id": gate_id, "passed": bool(passed), "details": details}


def _run_gates(engine: Any) -> list[dict[str, Any]]:
    rules = engine.rules
    orders = engine.orders
    items = engine.items
    revenue_statuses = list(rules["statuses"]["revenue"])

    # 1. No invalid dates remain in cleaned revenue-scope frames.
    invalid_order_dates = int(orders["order_dt"].isna().sum()) if len(orders) else 0
    invalid_item_dates = int(items["order_dt"].isna().sum()) if len(items) else 0
    date_gate = _gate(
        "no_invalid_dates",
        invalid_order_dates == 0 and invalid_item_dates == 0,
        {
            "orders_checked": int(len(orders)),
            "items_checked": int(len(items)),
            "invalid_order_dates_remaining": invalid_order_dates,
            "invalid_item_order_dates_remaining": invalid_item_dates,
        },
    )

    # 2. Orphan FKs are flagged for revenue but excluded from customer metrics.
    valid_ids = set(engine.valid_customer_ids)
    non_orphan = orders[~orders["is_orphan"]] if len(orders) else orders
    non_orphan_ids = set(non_orphan["customer_mapped"].dropna())
    missing_non_orphan = sorted(non_orphan_ids - valid_ids)
    orphan_ids = set(orders.loc[orders["is_orphan"], "customer_mapped"].dropna()) if len(orders) else set()
    orphan_leak = sorted(orphan_ids & valid_ids)
    orphan_count = int(orders["is_orphan"].sum()) if len(orders) else 0
    orphan_gate = _gate(
        "no_orphan_fk_in_customer_metrics",
        not missing_non_orphan and not orphan_leak,
        {
            "orphan_orders_excluded_from_customer_metrics": orphan_count,
            "orphan_share_pct": round(orphan_count / len(orders) * 100, 1) if len(orders) else 0.0,
            "non_orphan_orders": int(len(non_orphan)),
            "missing_non_orphan_customer_ids": len(missing_non_orphan),
            "orphan_ids_leaked_into_customer_scope": len(orphan_leak),
        },
    )

    # 3. Revenue reconciliation by row counts and order components.
    completed = orders[orders["status"].isin(revenue_statuses)] if len(orders) else orders
    monthly_counts_sum = int(completed.groupby("month")["id"].count().sum()) if len(completed) else 0
    if len(completed):
        component_diff = float(
            (completed["item_rev_usd"] + completed["shipping_usd"] - completed["revenue_usd"]).abs().max()
        )
        completed_revenue = round(float(completed["revenue_usd"].sum()), 2)
        completed_items = items[items["status"].isin(revenue_statuses)] if len(items) else items
        item_count = int(len(completed_items))
    else:
        component_diff, completed_revenue, item_count = 0.0, 0.0, 0
    revenue_gate = _gate(
        "revenue_reconciliation",
        monthly_counts_sum == len(completed) and component_diff <= 0.011 and completed_revenue >= 0,
        {
            "completed_orders": int(len(completed)),
            "monthly_order_counts_sum": monthly_counts_sum,
            "completed_item_lines": item_count,
            "max_order_component_diff_usd": round(component_diff, 4),
            "completed_revenue_usd": completed_revenue,
        },
    )

    # 4. Unique order ids after dedupe.
    unique_ids = bool(orders["id"].is_unique) if len(orders) else True
    duplicate_ids = int(orders["id"].duplicated().sum()) if len(orders) else 0
    unique_gate = _gate(
        "unique_order_ids",
        unique_ids,
        {"rows": int(len(orders)), "duplicate_order_ids": duplicate_ids},
    )

    # 5. Valid line items after item cleaning.
    if len(items):
        invalid_qty = int((items["qty"].isna() | (items["qty"] <= 0)).sum())
        invalid_price = int((items["price"].isna() | (items["price"] <= 0)).sum())
        invalid_discount = int((items["discount"].isna() | (items["discount"] < 0) | (items["discount"] > 100)).sum())
    else:
        invalid_qty = invalid_price = invalid_discount = 0
    items_gate = _gate(
        "valid_line_items",
        invalid_qty == 0 and invalid_price == 0 and invalid_discount == 0,
        {
            "rows": int(len(items)),
            "invalid_quantity": invalid_qty,
            "invalid_price": invalid_price,
            "invalid_discount": invalid_discount,
        },
    )

    return [date_gate, orphan_gate, revenue_gate, unique_gate, items_gate]


def run_validation_gates(
    tables: dict[str, Any] | None = None,
    ruleset: str = DEFAULT_RULESET,
    *,
    engine: Any = None,
) -> dict[str, Any]:
    """Run all validation gates on prepared frames and return a JSON report."""
    if engine is None:
        if tables is None:
            raise ValueError("tables or a prepared engine are required")
        engine, rules, _ = prepare_engine(tables, ruleset)
    else:
        rules = engine.rules
    gates = _run_gates(engine)
    passed_count = sum(1 for gate in gates if gate["passed"])
    return {
        "version": "v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "ruleset": rules["name"],
        "passed": passed_count == len(gates),
        "gates": gates,
        "summary": {
            "total": len(gates),
            "passed": passed_count,
            "failed": len(gates) - passed_count,
        },
        "policy": (
            "assertions run on post-cleaning prepared tables before metrics; "
            "orphan orders remain in revenue but are excluded from customer metrics"
        ),
    }


def assert_validation_gates(
    tables: dict[str, Any] | None = None,
    ruleset: str = DEFAULT_RULESET,
    *,
    engine: Any = None,
) -> dict[str, Any]:
    """Return the report when all gates pass; raise ValidationGateError otherwise."""
    report = run_validation_gates(tables, ruleset, engine=engine)
    if not report["passed"]:
        raise ValidationGateError(report)
    return report