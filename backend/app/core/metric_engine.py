"""Declarative business-rules and deterministic metric layer.

Rules live in YAML/JSON files under app/rules/. Code interprets the declared
cleaning, status, FX, revenue, promo, cohort/churn and channel definitions with
pandas. Every numeric output is wrapped with the rule, query and version that
produced it.
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import operator
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from app.core.anomaly import analyze_anomalies, apply_bulk_order_rule
from app.core.dq_engine import load_job_tables
from app.core.forecast import build_forecast_section

RULES_DIR = Path(__file__).resolve().parents[1] / "rules"
DEFAULT_RULESET = "harbor_hearth"

_REQUIRED_SECTIONS = (
    "name", "version", "period", "tables", "columns", "labels", "cleaning",
    "statuses", "currency", "revenue", "promotions", "cohorts", "channels",
    "products", "discounts", "support", "anomalies", "forecast",
)
_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
}
_MONTH_LABELS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def _month_label(month: str) -> str:
    return _MONTH_LABELS[int(str(month)[5:7]) - 1]


def _trace_numeric_tree(node: Any, n: Any, rule: str, query_prefix: str, path: str) -> Any:
    """Wrap every numeric leaf of an auxiliary report with {value, rule, query, version}."""
    if isinstance(node, dict):
        return {
            str(key): _trace_numeric_tree(value, n, rule, query_prefix, f"{path}.{key}")
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [
            _trace_numeric_tree(value, n, rule, query_prefix, f"{path}[{index}]")
            for index, value in enumerate(node)
        ]
    if isinstance(node, bool) or node is None or isinstance(node, str):
        return node
    if isinstance(node, (int, float)):
        return n(node, rule, f"{query_prefix} {path}")
    return node


def load_ruleset(name: str = DEFAULT_RULESET) -> tuple[dict[str, Any], Path]:
    """Load and minimally validate a named YAML/JSON ruleset from app/rules/."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name or "") or ".." in name:
        raise ValueError("Invalid ruleset name")
    path = next((RULES_DIR / f"{name}{ext}" for ext in (".yaml", ".yml", ".json")
                 if (RULES_DIR / f"{name}{ext}").is_file()), None)
    if path is None:
        raise FileNotFoundError(f"Unknown ruleset: {name}")
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        rules = json.loads(text)
    else:
        import yaml  # imported lazily so JSON rulesets work without PyYAML
        rules = yaml.safe_load(text)
    if not isinstance(rules, dict):
        raise ValueError(f"Ruleset {name} must be a mapping")
    missing = [section for section in _REQUIRED_SECTIONS if section not in rules]
    if missing:
        raise ValueError(f"Ruleset {name} missing section(s): {', '.join(missing)}")
    return rules, path


def list_rulesets() -> list[dict[str, Any]]:
    """List usable rulesets found in the rules directory."""
    found: dict[str, dict[str, Any]] = {}
    if not RULES_DIR.is_dir():
        return []
    for path in sorted(RULES_DIR.iterdir()):
        if path.suffix.lower() not in (".yaml", ".yml", ".json") or path.stem in found:
            continue
        try:
            rules, _ = load_ruleset(path.stem)
        except Exception:
            continue
        found[path.stem] = {
            "name": rules["name"],
            "version": rules["version"],
            "description": rules.get("description", ""),
        }
    return list(found.values())


def validate_ruleset_data(rules: Any, name: str) -> dict[str, Any]:
    """Validate an in-memory ruleset dict before saving it."""
    if not isinstance(rules, dict):
        raise ValueError(f"Ruleset {name} must be a mapping")
    missing = [section for section in _REQUIRED_SECTIONS if section not in rules]
    if missing:
        raise ValueError(f"Ruleset {name} missing section(s): {', '.join(missing)}")
    if not str(rules.get("name") or "").strip() or not str(rules.get("version") or "").strip():
        raise ValueError("Ruleset requires non-empty name and version")
    return rules


def save_ruleset(name: str, rules: dict[str, Any]) -> tuple[dict[str, Any], Path]:
    """Validate and atomically save a ruleset as YAML (or JSON if it already exists)."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name or "") or ".." in name:
        raise ValueError("Invalid ruleset name")
    rules = validate_ruleset_data(rules, name)
    RULES_DIR.mkdir(parents=True, exist_ok=True)
    existing = next(
        (RULES_DIR / f"{name}{ext}" for ext in (".yaml", ".yml", ".json")
         if (RULES_DIR / f"{name}{ext}").is_file()),
        None,
    )
    path = existing or (RULES_DIR / f"{name}.yaml")
    if path.suffix.lower() == ".json":
        text = json.dumps(rules, indent=2, ensure_ascii=False) + "\n"
    else:
        import yaml
        text = yaml.safe_dump(rules, sort_keys=False, allow_unicode=True)
    temp = path.with_name(f"{path.name}.tmp")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)
    loaded, saved_path = load_ruleset(name)
    return loaded, saved_path


def _pdate(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, format="mixed", errors="coerce")


def _eval_formula(expr: str, namespace: dict[str, Any]):
    """Safely evaluate a declarative arithmetic formula over dataframe columns."""
    tree = ast.parse(expr, mode="eval")

    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        if isinstance(node, ast.Name):
            if node.id not in namespace:
                raise ValueError(f"Unknown formula column: {node.id}")
            return namespace[node.id]
        if isinstance(node, ast.UnaryOp):
            value = walk(node.operand)
            if isinstance(node.op, ast.USub):
                return -value
            if isinstance(node.op, ast.UAdd):
                return value
        if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
            return _BINOPS[type(node.op)](walk(node.left), walk(node.right))
        raise ValueError(f"Unsupported formula expression: {expr}")

    return walk(tree)


def _apply_label(series: pd.Series, cfg: dict[str, Any]) -> pd.Series:
    """Normalize case/whitespace and map aliases declared in the ruleset."""
    text = series.fillna("").astype(str).str.strip()
    case = str(cfg.get("case", "lower")).lower()
    if case == "upper":
        text = text.str.upper()
    elif case == "title":
        text = text.str.title()
    else:
        text = text.str.lower()

    def key(value: Any) -> str:
        value = str(value).strip()
        if case == "upper":
            return value.upper()
        if case == "title":
            return value.title()
        return value.lower()

    values = cfg.get("values")
    if values:
        text = text.map({key(k): v for k, v in values.items()})
    if "missing" in cfg:
        text = text.fillna(cfg["missing"])
    return text


def _frame(
    df: pd.DataFrame,
    role: str,
    columns_cfg: dict[str, dict[str, str]],
    fields: list[str],
) -> pd.DataFrame:
    mapping = columns_cfg.get(role, {})
    missing = []
    data = {}
    for field in fields:
        col = mapping.get(field, field)
        if col not in df.columns:
            missing.append(f"{role}.{field} (column '{col}')")
        else:
            data[field] = df[col]
    if missing:
        raise ValueError(f"Ruleset column mapping missing: {', '.join(missing)}")
    return pd.DataFrame(data, index=df.index)


def _resolve_tables(rules: dict[str, Any], raw_tables: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    resolved: dict[str, pd.DataFrame] = {}
    missing = []
    lower_lookup = {str(k).lower(): k for k in raw_tables}
    for role, expected in rules["tables"].items():
        key = expected if expected in raw_tables else lower_lookup.get(str(expected).lower())
        df = raw_tables.get(key) if key is not None else None
        if df is None:
            missing.append(f"{role}:{expected}")
            continue
        if not isinstance(df, pd.DataFrame):
            df = pd.DataFrame(df)
        df = df.copy()
        df.columns = [str(col) for col in df.columns]
        resolved[role] = df
    if missing:
        available = ", ".join(map(str, raw_tables.keys())) or "none"
        raise ValueError(f"Missing required table(s): {', '.join(missing)}. Available tables: {available}")
    return resolved


def _mean_or_zero(series: pd.Series, digits: int) -> float:
    value = series.mean()
    return round(float(value), digits) if pd.notna(value) else 0.0


def unwrap_metrics(node: Any) -> Any:
    """Return a plain-value view of a traceable metrics tree."""
    if isinstance(node, dict):
        if set(node.keys()) == {"value", "rule", "query", "version"}:
            return node["value"]
        return {key: unwrap_metrics(value) for key, value in node.items()}
    if isinstance(node, list):
        return [unwrap_metrics(item) for item in node]
    return node


class _Metric:
    """Attach {value, rule, query, version} provenance to every numeric leaf."""

    def __init__(self, version: str):
        self.version = version

    def __call__(self, value: Any, rule: str, query: str):
        if value is None:
            return None
        if hasattr(value, "item"):
            value = value.item()
        if isinstance(value, bool):
            value = int(value)
        if isinstance(value, float):
            if not math.isfinite(value):
                return None
            value = float(value)
        return {"value": value, "rule": rule, "query": query, "version": self.version}


class _Engine:
    def __init__(self, rules: dict[str, Any]):
        self.rules = rules
        self.version = f"{rules['name']}@{rules['version']}"
        self.n = _Metric(self.version)
        self.cols = rules["columns"]
        self.labels = rules["labels"]
        self.clean = rules["cleaning"]

    def _attach_rate(self, frame: pd.DataFrame) -> pd.Series:
        if frame.empty:
            return pd.Series(dtype="float64", index=frame.index)
        keys = pd.MultiIndex.from_arrays([frame["month"], frame["currency_norm"]])
        rates = pd.Series(self.rate_map.reindex(keys).to_numpy(), index=frame.index, dtype="float64")
        missing = rates.isna()
        if missing.any():
            if self.rules["currency"].get("missing_rate", "error") == "error":
                pairs = frame.loc[missing, ["month", "currency_norm"]].drop_duplicates().head(5).to_dict("records")
                raise ValueError(f"Missing FX rate for {pairs}")
            rates = rates.fillna(float(self.rules["currency"].get("fallback_rate", 1.0)))
        return rates

    def prepare(self, raw_tables: dict[str, pd.DataFrame]) -> None:
        r = self.rules
        tables = _resolve_tables(r, raw_tables)
        self.tables = tables

        # Customers: normalize labels and collapse duplicate emails keeping the
        # earliest valid signup date (tie: lowest id); map duplicate ids on orders.
        customers = _frame(tables["customers"], "customers", self.cols, [
            "id", "email", "signup_date", "country", "acquisition_channel", "loyalty_tier",
        ])
        cc = self.clean["customers"]
        email = customers["email"].fillna("").astype(str).str.strip()
        if "lower" in cc.get("email_normalize", []):
            email = email.str.lower()
        if "upper" in cc.get("email_normalize", []):
            email = email.str.upper()
        customers["email_norm"] = email
        customers["signup_dt"] = _pdate(customers["signup_date"])
        customers["invalid_signup"] = customers["signup_dt"].isna()
        customers["country_norm"] = _apply_label(customers["country"], self.labels["country"])
        customers["channel_norm"] = _apply_label(customers["acquisition_channel"], self.labels["channel"])
        customers["tier_norm"] = _apply_label(customers["loyalty_tier"], self.labels["tier"])
        all_customers = customers
        if cc.get("dedupe_email", True):
            if cc.get("keep") != "earliest_valid_date_then_id":
                raise ValueError(f"Unsupported cleaning.customers.keep: {cc.get('keep')}")
            customers = customers.sort_values(
                ["email_norm", "invalid_signup", "signup_dt", "id"], na_position="last"
            ).drop_duplicates("email_norm", keep="first").copy()
        email_to_kept = dict(zip(customers["email_norm"], customers["id"]))
        self.id_map = dict(zip(all_customers["id"], all_customers["email_norm"].map(email_to_kept)))
        self.valid_customer_ids = set(customers["id"])
        self.customer_attrs = customers.set_index("id")[["channel_norm", "country_norm", "tier_norm"]]

        # Orders: drop exact duplicates + unparseable dates, normalize status/FX/promo.
        orders = _frame(tables["orders"], "orders", self.cols, [
            "id", "customer_id", "date", "status", "currency", "shipping_fee", "promo_code",
        ])
        oc = self.clean["orders"]
        if oc.get("drop_exact_duplicates", True):
            orders = orders.drop_duplicates().copy()
        orders["order_dt"] = _pdate(orders["date"])
        if oc.get("drop_invalid_dates", True):
            orders = orders[orders["order_dt"].notna()].copy()
        orders["month"] = orders["order_dt"].dt.strftime("%Y-%m")
        currency_cfg = r["currency"]
        if currency_cfg.get("join_on") != "order_month":
            raise ValueError(f"Unsupported currency.join_on: {currency_cfg.get('join_on')}")
        default_currency = str(currency_cfg.get("default", "USD")).strip().upper()
        currency = orders["currency"].fillna("").astype(str).str.strip().str.upper()
        orders["currency_norm"] = currency.where(currency != "", default_currency)
        orders["shipping_num"] = pd.to_numeric(orders["shipping_fee"], errors="coerce").fillna(0.0)
        if oc.get("map_duplicate_customer_ids", True):
            orders["customer_mapped"] = orders["customer_id"].map(self.id_map).fillna(orders["customer_id"])
        else:
            orders["customer_mapped"] = orders["customer_id"]
        orders["is_orphan"] = ~orders["customer_mapped"].isin(self.valid_customer_ids)
        promo_cfg = r["promotions"]
        promo = orders["promo_code"].fillna("").astype(str).str.strip()
        tokens = {str(token).strip().upper() for token in promo_cfg["no_promo_tokens"]}
        promo = promo.where(~promo.str.upper().isin(tokens), "")
        orders["promo_norm"] = (
            promo.str.upper() if str(promo_cfg.get("normalize", "upper")).lower() == "upper" else promo.str.lower()
        )

        # FX table indexed by (order month, currency) for the order-month join.
        fx = _frame(tables["fx"], "fx", self.cols, ["month", "currency", "rate"])
        fx["month_norm"] = fx["month"].astype(str).str.strip().str[:7]
        fx["currency_norm"] = fx["currency"].astype(str).str.strip().str.upper()
        fx["rate_num"] = pd.to_numeric(fx["rate"], errors="coerce")
        self.rate_map = (
            fx.drop_duplicates(["month_norm", "currency_norm"])
            .set_index(["month_norm", "currency_norm"])["rate_num"]
        )
        self.rate_map.index = self.rate_map.index.set_names([None, None])
        orders["rate"] = self._attach_rate(orders)
        self.orders = orders

        products = _frame(tables["products"], "products", self.cols, [
            "id", "name", "category", "unit_cost", "launch_date",
        ])
        products["unit_cost"] = pd.to_numeric(products["unit_cost"], errors="coerce")
        products["launch_dt"] = _pdate(products["launch_date"])
        products["launch_year"] = products["launch_dt"].dt.year

        # Items: validate rows, join orders by order id and products by product id,
        # apply the order-month FX rate and evaluate the declared USD formulas.
        items = _frame(tables["items"], "items", self.cols, [
            "order_id", "product_id", "quantity", "unit_price", "discount_pct",
        ])
        ic = self.clean["items"]
        items["qty"] = pd.to_numeric(items["quantity"], errors="coerce")
        items["price"] = pd.to_numeric(items["unit_price"], errors="coerce")
        items["discount"] = pd.to_numeric(items["discount_pct"], errors="coerce").fillna(
            float(ic.get("blank_discount_pct", 0))
        )
        low, high = ic.get("discount_range", [0, 100])
        bad = (
            items["qty"].isna() | (items["qty"] <= 0)
            | items["price"].isna() | (items["price"] <= 0)
            | ~items["product_id"].isin(products["id"])
            | (items["discount"] < low) | (items["discount"] > high)
        )
        if ic.get("drop_invalid", True):
            items = items[~bad].copy()
        order_cols = orders[[
            "id", "customer_mapped", "order_dt", "month", "status",
            "currency_norm", "shipping_num", "promo_norm", "is_orphan",
        ]].rename(columns={"id": "order_id"})
        items = items.merge(order_cols, on="order_id", how="inner")
        items = items.merge(
            products[["id", "name", "category", "unit_cost", "launch_year"]].rename(
                columns={"id": "product_id", "name": "product_name"}
            ),
            on="product_id",
            how="left",
        )
        items["rate"] = self._attach_rate(items)
        rev_cfg = r["revenue"]
        namespace = {
            "qty": items["qty"], "price": items["price"], "discount": items["discount"],
            "unit_cost": items["unit_cost"], "rate": items["rate"],
        }
        items["gross_usd"] = _eval_formula(rev_cfg["item_gross_formula"], namespace)
        items["net_usd"] = _eval_formula(rev_cfg["item_net_formula"], namespace)
        items["cogs_usd"] = _eval_formula(rev_cfg["item_cogs_formula"], namespace)
        item_revenue = items.groupby("order_id")["net_usd"].sum()
        orders["item_rev_usd"] = orders["id"].map(item_revenue).fillna(0.0)
        orders["shipping_usd"] = _eval_formula(
            rev_cfg["shipping_formula"], {"shipping_fee": orders["shipping_num"], "rate": orders["rate"]}
        )
        orders["revenue_usd"] = (orders["item_rev_usd"] + orders["shipping_usd"]).where(
            orders["status"].isin(r["statuses"]["revenue"]), 0.0
        )
        orders["total_qty"], orders["is_bulk"] = apply_bulk_order_rule(
            orders["id"], items["order_id"], items["qty"], float(rev_cfg["bulk_threshold"])
        )
        self.items = items

        tickets = _frame(tables["tickets"], "tickets", self.cols, [
            "created_at", "issue", "priority", "status",
            "first_response_hours", "resolution_hours", "csat", "order_id",
        ])
        tickets["created_dt"] = _pdate(tickets["created_at"])
        tickets["issue_norm"] = _apply_label(tickets["issue"], self.labels["ticket_issue"])
        tickets["priority_norm"] = _apply_label(tickets["priority"], self.labels["priority"])
        tickets["status_norm"] = _apply_label(tickets["status"], self.labels["ticket_status"])
        tickets["fr"] = pd.to_numeric(tickets["first_response_hours"], errors="coerce")
        tickets["res"] = pd.to_numeric(tickets["resolution_hours"], errors="coerce")
        tickets["csat_num"] = pd.to_numeric(tickets["csat"], errors="coerce")
        self.tickets = tickets

    def revenue(self) -> dict[str, Any]:
        r = self.rules
        n = self.n
        orders = self.orders
        rev_statuses = list(r["statuses"]["revenue"])
        completed = orders[orders["status"].isin(rev_statuses)].copy()
        self.completed = completed

        months = [
            period.strftime("%Y-%m")
            for period in pd.period_range(r["period"]["start"], r["period"]["end"], freq="M")
        ]
        monthly_rev = completed.groupby("month")["revenue_usd"].sum()
        monthly_orders = completed.groupby("month")["id"].count()
        monthly = []
        monthly_raw = []
        for month in months:
            rev = float(monthly_rev.get(month, 0.0))
            count = int(monthly_orders.get(month, 0))
            aov = round(rev / count, 2) if count else 0.0
            monthly.append({
                "month": month,
                "revenue_usd": n(
                    round(rev, 2), "revenue.item_net_formula",
                    f"orders[status in {rev_statuses} & month=='{month}'].revenue_usd.sum()",
                ),
                "orders": n(
                    count, "statuses.revenue",
                    f"orders[status in {rev_statuses} & month=='{month}'].count()",
                ),
                "aov": n(
                    aov, "revenue.item_net_formula",
                    f"revenue_usd.sum() / orders.count() for month=='{month}'",
                ),
            })
            monthly_raw.append({"month": month, "revenue_usd": round(rev, 2), "orders": count, "aov": aov})
        self.monthly_raw = monthly_raw

        years = [str(year) for year in r["period"]["years"]]
        annual = {}
        annual_raw = {}
        for year in years:
            subset = completed[completed["month"].str.startswith(year)]
            rev = float(subset["revenue_usd"].sum())
            count = int(len(subset))
            aov = round(rev / max(1, count), 2)
            annual[year] = {
                "revenue_usd": n(
                    round(rev, 2), "revenue.item_net_formula",
                    f"orders[status in {rev_statuses} & year=={year}].revenue_usd.sum()",
                ),
                "orders": n(
                    count, "statuses.revenue",
                    f"orders[status in {rev_statuses} & year=={year}].count()",
                ),
                "aov": n(
                    aov, "revenue.item_net_formula",
                    f"revenue_usd.sum() / orders.count() for year=={year}",
                ),
            }
            annual_raw[year] = {"revenue_usd": round(rev, 2), "orders": count, "aov": aov}
        for index in range(1, len(years)):
            previous_year, current_year = years[index - 1], years[index]
            previous_rev = annual_raw[previous_year]["revenue_usd"]
            current_rev = annual_raw[current_year]["revenue_usd"]
            growth = round((current_rev / previous_rev - 1) * 100, 1) if previous_rev else 0.0
            annual[f"yoy_{current_year}_pct"] = n(
                growth, "revenue.item_net_formula",
                f"(annual[{current_year}].revenue_usd / annual[{previous_year}].revenue_usd - 1) * 100",
            )
        self.annual_raw = annual_raw

        comparison_years = [str(year) for year in r["period"]["comparison_years"]]
        halves = {}
        halves_raw = {}
        for year in comparison_years:
            for label, month_numbers in (("H1", [1, 2, 3, 4, 5, 6]), ("H2", [7, 8, 9, 10, 11, 12])):
                subset = completed[
                    completed["order_dt"].dt.year.eq(int(year))
                    & completed["order_dt"].dt.month.isin(month_numbers)
                ]
                key = f"{year}_{label}"
                value = round(float(subset["revenue_usd"].sum()), 2)
                halves_raw[key] = value
                halves[key] = n(
                    value, "revenue.item_net_formula",
                    f"orders[status in {rev_statuses} & year=={year} & month in {label}].revenue_usd.sum()",
                )
        if len(comparison_years) >= 2:
            previous_year, current_year = comparison_years[-2], comparison_years[-1]
            for half in ("H1", "H2"):
                previous_value = halves_raw[f"{previous_year}_{half}"]
                current_value = halves_raw[f"{current_year}_{half}"]
                growth = round((current_value / previous_value - 1) * 100, 1) if previous_value else 0.0
                key = f"{half.lower()}_{current_year}_vs_{half.lower()}_{previous_year}_pct"
                halves_raw[key] = growth
                halves[key] = n(
                    growth, "revenue.item_net_formula",
                    f"(revenue[{current_year}_{half}] / revenue[{previous_year}_{half}] - 1) * 100",
                )
        for year in comparison_years:
            q4 = completed[
                completed["order_dt"].dt.year.eq(int(year))
                & completed["order_dt"].dt.month.isin([10, 11, 12])
            ]
            year_rev = annual_raw.get(year, {}).get("revenue_usd", 0.0)
            share = round(float(q4["revenue_usd"].sum()) / year_rev * 100, 1) if year_rev else 0.0
            halves[f"q4_share_{year}_pct"] = n(
                share, "revenue.item_net_formula",
                f"orders[completed & year=={year} & month in Q4].revenue_usd.sum() / annual[{year}].revenue_usd * 100",
            )
        self.halves_raw = halves_raw

        status_cfg = r["statuses"]
        returns = orders[orders["status"].isin(status_cfg["return_scope"])]
        returned_orders = returns[returns["status"].isin(status_cfg["return_statuses"])]
        return_rate = round(len(returned_orders) / len(returns) * 100, 1) if len(returns) else 0.0
        total_revenue = float(completed["revenue_usd"].sum())
        bulk = completed[completed["is_bulk"]]
        bulk_revenue = float(bulk["revenue_usd"].sum())
        threshold = r["revenue"]["bulk_threshold"]
        return_statuses = list(status_cfg["return_statuses"])
        excluded_statuses = list(status_cfg["excluded"])
        return_status = return_statuses[0] if return_statuses else "returned"
        refund_status = return_statuses[1] if len(return_statuses) > 1 else "refunded"
        cancelled_status = excluded_statuses[0] if excluded_statuses else "cancelled"
        pending_status = excluded_statuses[1] if len(excluded_statuses) > 1 else "pending"

        top_months = []
        for row in sorted(monthly_raw, key=lambda item: -item["revenue_usd"])[:3]:
            top_months.append({
                "month": row["month"],
                "revenue_usd": n(
                    row["revenue_usd"], "revenue.item_net_formula",
                    f"orders[completed & month=='{row['month']}'].revenue_usd.sum(); top 3 revenue months",
                ),
            })

        return {
            "monthly": monthly,
            "annual": annual,
            "halves": halves,
            "completed_orders": n(
                int(len(completed)), "statuses.revenue",
                f"orders[status in {rev_statuses}].count()",
            ),
            "aov_usd": n(
                round(total_revenue / len(completed), 2) if len(completed) else 0.0,
                "revenue.item_net_formula",
                f"orders[status in {rev_statuses}].revenue_usd.sum() / count()",
            ),
            "return_refund_rate_pct": n(
                return_rate, "statuses.return_scope",
                f"orders[status in return_statuses].count() / orders[status in {status_cfg['return_scope']}].count() * 100",
            ),
            "returned_orders": n(
                int((returns["status"] == return_status).sum()), "statuses.return_statuses",
                f"orders[status=='{return_status}'].count()",
            ),
            "refunded_orders": n(
                int((returns["status"] == refund_status).sum()), "statuses.return_statuses",
                f"orders[status=='{refund_status}'].count()",
            ),
            "cancelled_orders": n(
                int((orders["status"] == cancelled_status).sum()), "statuses.excluded",
                f"orders[status=='{cancelled_status}'].count()",
            ),
            "pending_orders": n(
                int((orders["status"] == pending_status).sum()), "statuses.excluded",
                f"orders[status=='{pending_status}'].count()",
            ),
            "bulk_orders": n(
                int(len(bulk)), "revenue.bulk_threshold",
                f"completed orders[sum(item qty) >= {threshold}].count()",
            ),
            "bulk_revenue_usd": n(
                round(bulk_revenue, 2), "revenue.bulk_threshold",
                f"completed orders[sum(item qty) >= {threshold}].revenue_usd.sum()",
            ),
            "bulk_revenue_share_pct": n(
                round(bulk_revenue / total_revenue * 100, 1) if total_revenue else 0.0,
                "revenue.bulk_threshold",
                f"bulk orders.revenue_usd.sum() / completed orders.revenue_usd.sum() * 100",
            ),
            "bulk_avg_order_value": n(
                _mean_or_zero(bulk["revenue_usd"], 2), "revenue.bulk_threshold",
                f"completed orders[sum(item qty) >= {threshold}].revenue_usd.mean()",
            ),
            "top_months": top_months,
        }

    def support(self) -> dict[str, Any]:
        r = self.rules
        n = self.n
        cfg = r["support"]
        tickets = self.tickets
        orders = self.orders
        valid = tickets[tickets["created_dt"].notna()].copy()
        as_of = pd.Timestamp(cfg["as_of"])
        valid["open_age_h"] = (as_of - valid["created_dt"]).dt.total_seconds() / 3600
        sla_cfg = cfg["priority_sla_hours"]
        default_sla = float(sla_cfg.get("default", 48))
        priority_sla = {
            str(key).title(): float(value)
            for key, value in sla_cfg.items()
            if str(key).lower() != "default"
        }
        valid["sla_h"] = valid["priority_norm"].map(priority_sla).fillna(default_sla)
        resolution_sla = float(cfg["resolution_sla_hours"])
        open_age_limit = float(cfg["open_age_hours"])
        open_status = str(cfg["open_status"]).title()
        valid["breach"] = (
            (valid["fr"] > valid["sla_h"])
            | (valid["res"] > resolution_sla)
            | ((valid["status_norm"] == open_status) & (valid["open_age_h"] > open_age_limit))
        )
        ticket_count = int(len(tickets))
        valid_count = int(len(valid))
        issue_mix = []
        for issue, count in valid["issue_norm"].value_counts().items():
            issue_text = str(issue)
            issue_mix.append({
                "issue": issue_text,
                "count": n(
                    int(count), "labels.ticket_issue",
                    f"tickets[created_at valid & issue_norm=='{issue_text}'].count()",
                ),
                "share_pct": n(
                    round(int(count) / ticket_count * 100, 1) if ticket_count else 0.0,
                    "labels.ticket_issue",
                    f"tickets[issue_norm=='{issue_text}'].count() / all tickets * 100",
                ),
            })
        priority_mix = {}
        for priority, count in valid["priority_norm"].value_counts().items():
            priority_mix[str(priority)] = n(
                round(int(count) / valid_count * 100, 1) if valid_count else 0.0,
                "labels.priority",
                f"valid_tickets[priority_norm=='{priority}'].count() / valid tickets * 100",
            )
        valid_orders_count = int(len(orders))
        result = {
            "tickets": n(ticket_count, "support.as_of", "tickets.count()"),
            "valid_created_at": n(
                valid_count, "support.as_of", "tickets[created_at parseable].count()",
            ),
            "tickets_per_1k_orders": n(
                round(ticket_count / valid_orders_count * 1000, 1) if valid_orders_count else 0.0,
                "support.as_of",
                "tickets.count() / valid_orders.count() * 1000",
            ),
            "issue_mix": issue_mix,
            "priority_mix": priority_mix,
            "sla_breach_rate_pct": n(
                round(float(valid["breach"].mean()) * 100, 1) if valid_count else 0.0,
                "support.priority_sla_hours",
                "valid_tickets[first_response > priority SLA | resolution > resolution SLA | open age > open SLA].mean() * 100",
            ),
            "avg_first_response_h": n(
                _mean_or_zero(valid["fr"], 1), "support.as_of",
                "valid_tickets.first_response_hours.mean()",
            ),
            "avg_resolution_h": n(
                _mean_or_zero(valid["res"], 1), "support.as_of",
                "valid_tickets.resolution_hours.mean()",
            ),
            "csat_avg": n(
                _mean_or_zero(valid["csat_num"], 2), "support.as_of",
                "valid_tickets.csat.mean()",
            ),
            "csat_response_rate_pct": n(
                round(float(valid["csat_num"].notna().mean()) * 100, 1) if valid_count else 0.0,
                "support.as_of",
                "valid_tickets.csat.notna().mean() * 100",
            ),
            "open_ticket_share_pct": n(
                round(float((valid["status_norm"] == open_status).mean()) * 100, 1) if valid_count else 0.0,
                "support.open_status",
                f"valid_tickets[status_norm=='{open_status}'].mean() * 100",
            ),
        }
        for year in [str(year) for year in cfg["ticket_rate_years"]]:
            year_tickets = int((tickets["created_dt"].dt.year == int(year)).sum())
            year_orders = int((orders["order_dt"].dt.year == int(year)).sum())
            result[f"tickets_per_1k_{year}"] = n(
                round(year_tickets / year_orders * 1000, 1) if year_orders else 0.0,
                "support.ticket_rate_years",
                f"tickets[year(created_at)=={year}].count() / orders[year(order_date)=={year}].count() * 1000",
            )
        self.support_valid = valid
        return result

    def channels(self) -> dict[str, Any]:
        r = self.rules
        n = self.n
        cohort_cfg = r["cohorts"]
        channel_cfg = r["channels"]
        orders = self.orders
        first_scope = orders[orders["status"].isin(cohort_cfg["first_order_statuses"])]
        if cohort_cfg.get("exclude_orphans", True):
            first_scope = first_scope[~first_scope["is_orphan"]]
        first_scope = first_scope.copy()
        self.customer_orders = first_scope
        first = first_scope.groupby("customer_mapped")["order_dt"].min().rename("first_dt").reset_index()
        cohort = first.merge(self.customer_attrs, left_on="customer_mapped", right_index=True, how="left")
        cohort["first_year"] = cohort["first_dt"].dt.year
        self.cohort = cohort

        spend = _frame(self.tables["spend"], "spend", self.cols, ["month", "channel", "amount"])
        spend["month_norm"] = spend["month"].astype(str).str.strip().str[:7]
        spend["year"] = spend["month_norm"].str[:4]
        spend["amount_num"] = pd.to_numeric(spend["amount"], errors="coerce")
        spend["channel_norm"] = _apply_label(spend["channel"], self.labels["channel"])
        self.spend = spend
        order_list = [str(channel) for channel in channel_cfg["order"]]
        paid_list = [str(channel) for channel in channel_cfg["paid"]]
        paid_set = set(paid_list)
        years = [str(year) for year in r["period"]["years"]]

        def year_block(year: str):
            year_spend = spend[spend["year"] == year].groupby("channel_norm")["amount_num"].sum()
            year_customers = cohort[cohort["first_year"] == int(year)].groupby("channel_norm").size()
            rows = []
            raw_rows: dict[str, dict[str, Any]] = {}
            for channel in order_list:
                spend_value = float(year_spend.get(channel, 0.0))
                customer_count = int(year_customers.get(channel, 0))
                cac = round(spend_value / customer_count, 2) if (customer_count and channel in paid_set) else None
                rows.append({
                    "channel": channel,
                    "spend_usd": n(
                        round(spend_value, 2), "channels.order",
                        f"spend[year=={year} & channel=='{channel}'].spend_usd.sum()",
                    ),
                    "new_customers": n(
                        customer_count, "cohorts.first_order_statuses",
                        f"first_completed_orders[year=={year} & channel=='{channel}'].customers.count()",
                    ),
                    "cac_usd": n(
                        cac, "channels.paid",
                        f"spend_usd / new_customers for channel=='{channel}' when channel in paid",
                    ),
                })
                raw_rows[channel] = {
                    "spend": round(spend_value, 2),
                    "new": customer_count,
                    "cac": cac,
                }
            total_new = int(year_customers.sum())
            total_spend = float(year_spend.sum())
            paid_new = int(year_customers.reindex(paid_list).fillna(0).sum())
            paid_spend = float(year_spend.reindex(paid_list).fillna(0).sum())
            block = {
                "rows": rows,
                "total_new_customers": n(
                    total_new, "cohorts.first_order_statuses",
                    f"first_completed_orders[year=={year}].customers.count()",
                ),
                "total_spend_usd": n(
                    round(total_spend, 2), "channels.order",
                    f"spend[year=={year}].spend_usd.sum()",
                ),
                "blended_cac_usd": n(
                    round(total_spend / total_new, 2) if total_new else 0.0,
                    "channels.order",
                    f"spend[year=={year}].spend_usd.sum() / new_customers[year=={year}].count()",
                ),
                "paid_cac_usd": n(
                    round(paid_spend / paid_new, 2) if paid_new else 0.0,
                    "channels.paid",
                    f"spend[year=={year} & channel in paid].sum() / new_customers[year=={year} & channel in paid].count()",
                ),
                "paid_new_customers": n(
                    paid_new, "channels.paid",
                    f"new_customers[year=={year} & channel in paid].count()",
                ),
                "paid_spend_usd": n(
                    round(paid_spend, 2), "channels.paid",
                    f"spend[year=={year} & channel in paid].spend_usd.sum()",
                ),
            }
            return block, raw_rows

        annual = {}
        annual_raw = {}
        totals_raw = {}
        for year in years:
            block, raw_rows = year_block(year)
            annual[year] = block
            annual_raw[year] = raw_rows
            totals_raw[year] = {
                "total_new_customers": block["total_new_customers"]["value"],
                "total_spend_usd": block["total_spend_usd"]["value"],
            }
        self.channel_annual_raw = annual_raw
        self.channel_totals_raw = totals_raw

        cohort_year = str(cohort_cfg["year"])
        c24 = cohort[cohort["first_year"] == int(cohort_year)].copy()
        customer_orders = self.customer_orders
        ord24 = customer_orders[
            customer_orders["customer_mapped"].isin(c24["customer_mapped"])
        ].merge(c24[["customer_mapped", "first_dt", "channel_norm"]], on="customer_mapped", how="left")
        window = pd.Timedelta(days=int(cohort_cfg["ltv_window_days"]))
        ord24 = ord24[
            (ord24["order_dt"] >= ord24["first_dt"]) & (ord24["order_dt"] <= ord24["first_dt"] + window)
        ].copy()
        ltv = ord24.groupby("customer_mapped")["revenue_usd"].sum().rename("ltv12").reset_index()
        c24 = c24.merge(ltv, on="customer_mapped", how="left")
        c24["ltv12"] = c24["ltv12"].fillna(0.0)
        self.c24 = c24
        ltv_by_channel = c24.groupby("channel_norm")["ltv12"].agg(["mean", "count"])
        ord24["offset"] = (
            (ord24["order_dt"].dt.year - ord24["first_dt"].dt.year) * 12
            + (ord24["order_dt"].dt.month - ord24["first_dt"].dt.month)
        )
        ord24 = ord24.sort_values(["customer_mapped", "order_dt"])
        ord24["is_repeat"] = ord24.duplicated("customer_mapped", keep="first")
        self.ord24 = ord24
        per_customer = (
            ord24[ord24["is_repeat"]]
            .groupby(["channel_norm", "customer_mapped", "offset"])["revenue_usd"]
            .sum()
            .reset_index()
        )
        cohort_rows = []
        base_rows = annual[cohort_year]["rows"]
        max_payback = int(cohort_cfg["payback_max_month"])
        for index, channel in enumerate(order_list):
            row = dict(base_rows[index])
            raw = annual_raw[cohort_year][channel]
            customer_count = int(ltv_by_channel["count"].get(channel, 0))
            mean_ltv = float(ltv_by_channel["mean"].get(channel, 0.0))
            cac = raw["cac"]
            ratio = round(mean_ltv / cac, 2) if cac else None
            payback = None
            if cac and customer_count:
                subset = per_customer[per_customer["channel_norm"] == channel]
                by_offset = subset.groupby("offset")["revenue_usd"].sum()
                cumulative = 0.0
                for offset in range(0, max_payback + 1):
                    cumulative += float(by_offset.get(offset, 0.0))
                    if cumulative / customer_count >= cac:
                        payback = offset
                        break
            row["ltv12_usd"] = n(
                round(mean_ltv, 2), "cohorts.ltv_window_days",
                f"mean(customer revenue within {cohort_cfg['ltv_window_days']} days of first order) for {cohort_year} cohort & channel=='{channel}'",
            )
            row["ltv_cac_ratio"] = n(
                ratio, "channels.paid",
                f"ltv12_usd / cac_usd for channel=='{channel}'",
            )
            row["payback_month"] = n(
                payback, "cohorts.payback_max_month",
                f"first month offset <= {max_payback} where cumulative repeat revenue per customer >= cac_usd for channel=='{channel}'",
            )
            cohort_rows.append(row)
        return {"annual": annual, "cohort_2024": cohort_rows}

    def retention(self) -> dict[str, Any]:
        r = self.rules
        n = self.n
        cfg = r["cohorts"]
        churn_cfg = cfg["churn"]
        c24 = self.c24.copy()
        customer_orders = self.customer_orders
        cohort_year = str(cfg["year"])
        ret_orders = customer_orders[
            customer_orders["customer_mapped"].isin(c24["customer_mapped"])
        ].merge(c24[["customer_mapped", "first_dt"]], on="customer_mapped", how="left")
        ret_orders["offset"] = (
            (ret_orders["order_dt"].dt.year - ret_orders["first_dt"].dt.year) * 12
            + (ret_orders["order_dt"].dt.month - ret_orders["first_dt"].dt.month)
        )
        ret_orders["quarter"] = ret_orders["first_dt"].dt.quarter
        c24["quarter"] = c24["first_dt"].dt.quarter
        offsets = [int(offset) for offset in cfg["retention_offsets"]]

        def retention_for(size: int, active: dict[int, int]) -> dict[str, Any]:
            row = {}
            for offset in offsets:
                value = round(active.get(offset, 0) / size * 100, 1) if size else None
                row[f"M{offset}"] = n(
                    value, "cohorts.retention_offsets",
                    f"distinct cohort customers with a completed order in calendar month offset {offset} / cohort_size * 100",
                )
            return row

        quarterly = []
        for quarter in (1, 2, 3, 4):
            size = int((c24["quarter"] == quarter).sum())
            subset = ret_orders[ret_orders["quarter"] == quarter]
            active = subset.groupby("offset")["customer_mapped"].nunique().to_dict()
            row = {
                "cohort": f"{cohort_year}-Q{quarter}",
                "size": n(
                    size, "cohorts.year",
                    f"{cohort_year} first-order cohort customers with first-order quarter == {quarter}",
                ),
            }
            row.update(retention_for(size, active))
            quarterly.append(row)

        overall_active = ret_orders.groupby("offset")["customer_mapped"].nunique().to_dict()
        overall = retention_for(len(c24), overall_active)
        overall["cohort_size"] = n(
            int(len(c24)), "cohorts.year", f"{cohort_year} first-order cohort size",
        )

        repeat_counts = self.ord24.groupby("customer_mapped").size()
        repeat_rate = (
            round(float((repeat_counts >= 2).sum()) / len(c24) * 100, 1) if len(c24) else 0.0
        )

        churn_year = int(churn_cfg["year"])
        churn_months = [int(month) for month in churn_cfg["months"]]
        h1 = c24[
            c24["first_dt"].dt.year.eq(churn_year)
            & c24["first_dt"].dt.month.isin(churn_months)
        ].copy()
        cutoff = pd.Timestamp(churn_cfg["cutoff"])
        last_order = (
            customer_orders[customer_orders["customer_mapped"].isin(h1["customer_mapped"])]
            .groupby("customer_mapped")["order_dt"].max()
        )
        h1["last_dt"] = h1["customer_mapped"].map(last_order)
        h1["churned"] = h1["last_dt"] < cutoff
        churn_rows = []
        for channel, group in h1.groupby("channel_norm"):
            churn_rows.append((
                str(channel),
                int(len(group)),
                round(float(group["churned"].mean()) * 100, 1),
            ))
        churn_rows.sort(key=lambda item: -item[1])
        churn_by_channel = [
            {
                "channel": channel,
                "customers": n(
                    count, "cohorts.churn",
                    f"churn cohort customers[customers & channel=='{channel}'].count()",
                ),
                "churn_pct": n(
                    pct, "cohorts.churn",
                    f"churn cohort[channel=='{channel}'].churned.mean() * 100",
                ),
            }
            for channel, count, pct in churn_rows
        ]
        churn_rate = round(float(h1["churned"].mean()) * 100, 1) if len(h1) else 0.0

        return {
            "quarterly_cohorts": quarterly,
            f"overall_{cohort_year}": overall,
            "repeat_rate_12m_pct": n(
                repeat_rate, "cohorts.ltv_window_days",
                f"share of {cohort_year} cohort with >= 2 completed orders within {cfg['ltv_window_days']} days of first order",
            ),
            "churn_definition": churn_cfg["definition"],
            "churn_rate_pct": n(
                churn_rate, "cohorts.churn",
                f"share of churn cohort with no completed order on/after {churn_cfg['cutoff']} * 100",
            ),
            "churn_cohort_size": n(
                int(len(h1)), "cohorts.churn",
                f"customers in {churn_year} months {churn_months} first-order cohort",
            ),
            "churn_by_channel": churn_by_channel,
        }

    def products(self) -> dict[str, Any]:
        r = self.rules
        n = self.n
        cfg = r["products"]
        items = self.items
        tickets = self.tickets
        rev_statuses = r["statuses"]["revenue"]
        scope_statuses = r["statuses"]["return_scope"]
        return_statuses = r["statuses"]["return_statuses"]
        completed_items = items[items["status"].isin(rev_statuses)]
        scope_items = items[items["status"].isin(scope_statuses)]
        self.completed_items = completed_items

        raw_categories = []
        for category, group in completed_items.groupby("category"):
            scope = scope_items[scope_items["category"] == category]
            revenue_raw = float(group["net_usd"].sum())
            cogs = float(group["cogs_usd"].sum())
            units = int(group["qty"].sum())
            returned = scope[scope["status"].isin(return_statuses)]
            margin = round((revenue_raw - cogs) / revenue_raw * 100, 1) if revenue_raw else 0.0
            return_rate = round(len(returned) / len(scope) * 100, 1) if len(scope) else 0.0
            raw_categories.append({
                "category": str(category),
                "revenue_raw": revenue_raw,
                "revenue_usd": round(revenue_raw, 2),
                "units": units,
                "margin": margin,
                "return_rate": return_rate,
            })

        order_categories = items[["order_id", "category"]].drop_duplicates()
        orders_per_category = order_categories.groupby("category")["order_id"].nunique()
        ticket_categories = tickets[["order_id"]].merge(order_categories, on="order_id", how="inner")
        tickets_per_category = ticket_categories.groupby("category").size()
        for record in raw_categories:
            category = record["category"]
            order_count = int(orders_per_category.get(category, 0))
            record["tickets_per_1k"] = (
                round(int(tickets_per_category.get(category, 0)) / order_count * 1000, 1)
                if order_count else 0.0
            )

        total_category_revenue = sum(record["revenue_usd"] for record in raw_categories)
        categories = []
        for record in sorted(raw_categories, key=lambda item: -item["revenue_usd"]):
            category = record["category"]
            categories.append({
                "category": category,
                "revenue_usd": n(
                    record["revenue_usd"], "revenue.item_net_formula",
                    f"completed_items[category=='{category}'].net_usd.sum()",
                ),
                "units_sold": n(
                    record["units"], "revenue.item_net_formula",
                    f"completed_items[category=='{category}'].qty.sum()",
                ),
                "gross_margin_pct": n(
                    record["margin"], "revenue.item_cogs_formula",
                    f"(revenue_usd - cogs_usd) / revenue_usd * 100 for completed_items[category=='{category}']",
                ),
                "return_rate_pct": n(
                    record["return_rate"], "statuses.return_scope",
                    f"items[category=='{category}' & status in {scope_statuses} & status in {return_statuses}].count() / in-scope items * 100",
                ),
                "revenue_share_pct": n(
                    round(record["revenue_usd"] / total_category_revenue * 100, 1) if total_category_revenue else 0.0,
                    "revenue.item_net_formula",
                    f"category[{category}].revenue_usd / sum(category revenue_usd) * 100",
                ),
                "tickets_per_1k_orders": n(
                    record["tickets_per_1k"], "support.as_of",
                    f"tickets matching orders containing category=='{category}' / orders containing category '{category}' * 1000",
                ),
            })

        product_revenue = (
            completed_items.groupby(["product_id", "product_name", "category"])
            .agg(revenue=("net_usd", "sum"), cogs=("cogs_usd", "sum"), units=("qty", "sum"))
            .reset_index()
        )
        product_revenue["margin"] = (
            (product_revenue["revenue"] - product_revenue["cogs"]) / product_revenue["revenue"] * 100
        )
        top_products = []
        for row in product_revenue.sort_values("revenue", ascending=False).head(int(cfg["top_n"])).itertuples():
            top_products.append({
                "product_id": str(row.product_id),
                "product_name": str(row.product_name),
                "category": str(row.category),
                "revenue_usd": n(
                    round(float(row.revenue), 2), "revenue.item_net_formula",
                    f"completed_items[product_id=='{row.product_id}'].net_usd.sum(); top {cfg['top_n']} by revenue",
                ),
                "units": n(
                    int(row.units), "revenue.item_net_formula",
                    f"completed_items[product_id=='{row.product_id}'].qty.sum()",
                ),
                "margin_pct": n(
                    round(float(row.margin), 1), "revenue.item_cogs_formula",
                    f"(revenue_usd - cogs_usd) / revenue_usd * 100 for product_id=='{row.product_id}'",
                ),
            })

        scope_products = (
            scope_items.groupby(["product_id", "product_name", "category"])
            .agg(units=("qty", "sum"), revenue=("net_usd", "sum"), cogs=("cogs_usd", "sum"))
            .reset_index()
        )
        scope_products = scope_products[scope_products["units"] >= float(cfg["bottom_min_units"])].copy()
        scope_products["margin"] = (
            (scope_products["revenue"] - scope_products["cogs"]) / scope_products["revenue"] * 100
        )
        bottom_products = []
        for row in scope_products.sort_values("margin").head(int(cfg["bottom_n"])).itertuples():
            bottom_products.append({
                "product_id": str(row.product_id),
                "product_name": str(row.product_name),
                "category": str(row.category),
                "units": n(
                    int(row.units), "revenue.item_net_formula",
                    f"in-scope items[product_id=='{row.product_id}'].qty.sum(); units >= {cfg['bottom_min_units']}",
                ),
                "margin_pct": n(
                    round(float(row.margin), 1), "revenue.item_cogs_formula",
                    f"(revenue_usd - cogs_usd) / revenue_usd * 100 for in-scope product_id=='{row.product_id}'",
                ),
            })

        launch_year = int(cfg["launch_year"])
        launch_text = str(launch_year)
        launch_revenue = float(completed_items[
            (completed_items["launch_year"] == launch_year)
            & (completed_items["month"].str[:4] == launch_text)
        ]["net_usd"].sum())
        launch_year_revenue = float(
            completed_items[completed_items["month"].str[:4] == launch_text]["net_usd"].sum()
        )
        launch_share = (
            round(launch_revenue / launch_year_revenue * 100, 1) if launch_year_revenue else 0.0
        )

        focus = str(cfg["focus_category"])
        focus_record = next((record for record in raw_categories if record["category"] == focus), None)
        other_records = [record for record in raw_categories if record["category"] != focus]
        if focus_record is None:
            raise ValueError(f"Focus category '{focus}' not found in product categories")
        other_return = (
            round(float(pd.Series([record["return_rate"] for record in other_records]).mean()), 1)
            if other_records else 0.0
        )
        other_tickets = (
            round(float(pd.Series([record["tickets_per_1k"] for record in other_records]).mean()), 1)
            if other_records else 0.0
        )
        lighting_vs_others = {
            "lighting_return_rate_pct": n(
                focus_record["return_rate"], "products.focus_category",
                f"return_rate_pct for category=='{focus}'",
            ),
            "other_categories_avg_return_rate_pct": n(
                other_return, "products.focus_category",
                f"mean(return_rate_pct) across categories != '{focus}'",
            ),
            "lighting_tickets_per_1k_orders": n(
                focus_record["tickets_per_1k"], "products.focus_category",
                f"tickets_per_1k_orders for category=='{focus}'",
            ),
            "other_categories_avg_tickets_per_1k_orders": n(
                other_tickets, "products.focus_category",
                f"mean(tickets_per_1k_orders) across categories != '{focus}'",
            ),
            "lighting_margin_pct": n(
                focus_record["margin"], "products.focus_category",
                f"gross_margin_pct for category=='{focus}'",
            ),
        }

        return {
            "categories": categories,
            "top_products": top_products,
            "bottom_margin_products": bottom_products,
            f"new_{launch_year}_launch_revenue_share_pct": n(
                launch_share, "products.launch_year",
                f"completed_items[launch_year=={launch_year} & sale year=={launch_year}].net_usd.sum() / completed_items[sale year=={launch_year}].net_usd.sum() * 100",
            ),
            "lighting_vs_others": lighting_vs_others,
        }

    def discounts(self) -> dict[str, Any]:
        r = self.rules
        n = self.n
        cfg = r["discounts"]
        comp = self.completed_items
        orders = self.orders
        rev_statuses = r["statuses"]["revenue"]
        gross = float(comp["gross_usd"].sum())
        net = float(comp["net_usd"].sum())
        discounted_items = comp[comp["discount"] > 0]

        def bucket_query(bucket: dict[str, Any]) -> str:
            parts = []
            if bucket.get("min") is not None:
                parts.append(f"discount {'>' if bucket.get('min_exclusive') else '>='} {bucket['min']}")
            if bucket.get("max") is not None:
                parts.append(f"discount <= {bucket['max']}")
            return " & ".join(parts) or "all rows"

        buckets = []
        for bucket in cfg["buckets"]:
            mask = pd.Series(True, index=comp.index)
            if bucket.get("min") is not None:
                if bucket.get("min_exclusive"):
                    mask &= comp["discount"] > bucket["min"]
                else:
                    mask &= comp["discount"] >= bucket["min"]
            if bucket.get("max") is not None:
                mask &= comp["discount"] <= bucket["max"]
            subset = comp[mask]
            revenue = float(subset["net_usd"].sum())
            cogs = float(subset["cogs_usd"].sum())
            label = str(bucket["label"])
            query = bucket_query(bucket)
            buckets.append({
                "bucket": label,
                "items": n(
                    int(len(subset)), "discounts.buckets",
                    f"completed_items[{query}].count()",
                ),
                "revenue_usd": n(
                    round(revenue, 2), "revenue.item_net_formula",
                    f"completed_items[{query}].net_usd.sum()",
                ),
                "revenue_share_pct": n(
                    round(revenue / net * 100, 1) if net else 0.0, "discounts.buckets",
                    f"completed_items[{query}].net_usd.sum() / completed_items.net_usd.sum() * 100",
                ),
                "gross_margin_pct": n(
                    round((revenue - cogs) / revenue * 100, 1) if revenue else 0.0,
                    "revenue.item_cogs_formula",
                    f"(revenue_usd - cogs_usd) / revenue_usd * 100 for completed_items[{query}]",
                ),
            })

        exclude_bulk = bool(cfg.get("promo_aov_exclude_bulk", True))
        base = orders[orders["status"].isin(rev_statuses)]
        if exclude_bulk:
            base = base[~base["is_bulk"]]
        promo_orders = base[base["promo_norm"] != ""]
        nonpromo_orders = base[base["promo_norm"] == ""]
        promo_count = int(len(promo_orders))
        nonpromo_count = int(len(nonpromo_orders))
        denominator = promo_count + nonpromo_count

        def order_margin(order_ids) -> float:
            subset = comp[comp["order_id"].isin(order_ids)]
            revenue = float(subset["net_usd"].sum())
            cogs = float(subset["cogs_usd"].sum())
            return round((revenue - cogs) / revenue * 100, 1) if revenue else 0.0

        promo_counts = (
            orders[orders["status"].isin(rev_statuses) & (orders["promo_norm"] != "")]
            .groupby("promo_norm").size().sort_values(ascending=False)
        )
        top_n = cfg.get("top_promo_n")
        if top_n is not None:
            promo_counts = promo_counts.head(int(top_n))
        top_promo_codes = [
            {
                "code": str(code),
                "orders": n(
                    int(count), "promotions.normalize",
                    f"completed_orders[promo_norm=='{code}'].count()",
                ),
            }
            for code, count in promo_counts.items()
        ]
        basis = (
            f"completed orders excluding bulk orders (>={int(float(r['revenue']['bulk_threshold']))} units)"
            if exclude_bulk else "completed orders"
        )
        return {
            "completed_items": n(
                int(len(comp)), "statuses.revenue",
                f"items[status in {rev_statuses}].count()",
            ),
            "discounted_item_share_pct": n(
                round(len(discounted_items) / len(comp) * 100, 1) if len(comp) else 0.0,
                "discounts.buckets",
                "completed_items[discount > 0].count() / completed_items.count() * 100",
            ),
            "effective_discount_pct": n(
                round((gross - net) / gross * 100, 1) if gross else 0.0,
                "revenue.item_net_formula",
                "(gross_usd.sum() - net_usd.sum()) / gross_usd.sum() * 100 for completed items",
            ),
            "discounted_revenue_share_pct": n(
                round(float(discounted_items["net_usd"].sum()) / net * 100, 1) if net else 0.0,
                "discounts.buckets",
                "completed_items[discount > 0].net_usd.sum() / completed_items.net_usd.sum() * 100",
            ),
            "buckets": buckets,
            "promo_aov_basis": basis,
            "promo_order_share_pct": n(
                round(promo_count / denominator * 100, 1) if denominator else 0.0,
                "promotions.normalize",
                f"promo orders / ({basis}) * 100",
            ),
            "promo_orders_aov_usd": n(
                _mean_or_zero(promo_orders["revenue_usd"], 2), "promotions.normalize",
                f"mean(revenue_usd) for promo orders ({basis})",
            ),
            "nonpromo_orders_aov_usd": n(
                _mean_or_zero(nonpromo_orders["revenue_usd"], 2), "promotions.no_promo_tokens",
                f"mean(revenue_usd) for non-promo orders ({basis})",
            ),
            "promo_margin_pct": n(
                order_margin(promo_orders["id"]), "promotions.normalize",
                f"(completed item net revenue - cogs) / net revenue * 100 for promo orders ({basis})",
            ),
            "nonpromo_margin_pct": n(
                order_margin(nonpromo_orders["id"]), "promotions.no_promo_tokens",
                f"(completed item net revenue - cogs) / net revenue * 100 for non-promo orders ({basis})",
            ),
            "top_promo_codes": top_promo_codes,
        }

    def anomalies(self) -> dict[str, Any]:
        r = self.rules
        n = self.n
        cfg = r["anomalies"]
        spike = cfg["spend_spike"]
        spend = self.spend
        channel = str(spike["channel"])
        month = str(spike["month"])
        spike_year = str(spike["year"])
        channel_slug = channel.lower()
        month_slug = _month_label(month)
        baseline_months = [str(item) for item in spike["baseline_months"]]

        channel_spend = (
            spend[spend["channel_norm"] == channel]
            .groupby("month_norm")["amount_num"].sum()
        )
        spike_spend = float(channel_spend.get(month, 0.0))
        baseline = channel_spend.reindex(baseline_months)
        median = float(baseline.median())
        channel_year_spend = spend[
            (spend["channel_norm"] == channel) & (spend["year"] == spike_year)
        ]["amount_num"].sum()
        other_year_spend = spend[
            (spend["channel_norm"] != channel) & (spend["year"] == spike_year)
        ]["amount_num"].sum()
        channel_year_total = float(channel_year_spend)
        other_year_total = float(other_year_spend)
        excess = round(spike_spend - median, 2)
        baseline_slug = f"{_month_label(baseline_months[0])}_{_month_label(baseline_months[-1])}" if baseline_months else "baseline"

        completed = self.completed
        bulk = completed[completed["is_bulk"]]
        nonbulk = completed[~completed["is_bulk"]]
        total_revenue = float(completed["revenue_usd"].sum())
        bulk_revenue = float(bulk["revenue_usd"].sum())

        order_scope = self.orders[self.orders["status"].isin(r["statuses"]["return_scope"])]
        return_by_year = {}
        for year in [str(year) for year in r["period"]["years"]]:
            subset = order_scope[order_scope["order_dt"].dt.year == int(year)]
            rate = (
                round(float(subset["status"].isin(r["statuses"]["return_statuses"]).mean()) * 100, 1)
                if len(subset) else 0.0
            )
            return_by_year[year] = n(
                rate, "statuses.return_scope",
                f"orders[status in return_scope & year=={year}].status in return_statuses mean * 100",
            )

        marketing_efficiency = {}
        efficiency_raw = {}
        for year in [str(year) for year in r["period"]["years"]]:
            spend_value = float(spend[spend["year"] == year]["amount_num"].sum())
            revenue_value = float(self.annual_raw.get(year, {}).get("revenue_usd", 0.0))
            spend_usd = round(spend_value, 2)
            revenue_usd = round(revenue_value, 2)
            spend_pct = round(spend_value / revenue_value * 100, 1) if revenue_value else 0.0
            revenue_per_spend = round(revenue_value / spend_value, 2) if spend_value else 0.0
            marketing_efficiency[year] = {
                "spend_usd": n(spend_usd, "channels.order", f"spend[year=={year}].spend_usd.sum()"),
                "revenue_usd": n(revenue_usd, "revenue.item_net_formula", f"annual[{year}].revenue_usd"),
                "spend_pct_of_revenue": n(
                    spend_pct, "channels.order", f"spend[year=={year}].spend_usd.sum() / annual[{year}].revenue_usd * 100",
                ),
                "revenue_per_spend_dollar": n(
                    revenue_per_spend, "channels.order", f"annual[{year}].revenue_usd / spend[year=={year}].spend_usd.sum()",
                ),
            }
            efficiency_raw[year] = {"spend_usd": spend_usd, "revenue_usd": revenue_usd}

        comparison_years = [str(year) for year in r["period"]["comparison_years"]]
        previous_year, current_year = comparison_years[-2], comparison_years[-1]
        h2_spend = {}
        for year in (previous_year, current_year):
            mask = (
                (spend["year"] == year)
                & spend["month_norm"].str[5:7].astype(int).isin([7, 8, 9, 10, 11, 12])
            )
            h2_spend[year] = float(spend[mask]["amount_num"].sum())
        h2_growth = (
            round((h2_spend[current_year] / h2_spend[previous_year] - 1) * 100, 1)
            if h2_spend[previous_year] else 0.0
        )
        marketing_efficiency[f"h2_spend_growth_{current_year}_vs_{previous_year}_pct"] = n(
            h2_growth, "channels.order",
            f"(spend[H2 {current_year}] / spend[H2 {previous_year}] - 1) * 100",
        )
        marketing_efficiency[f"h2_spend_{previous_year}_usd"] = n(
            round(h2_spend[previous_year], 2), "channels.order",
            f"spend[year=={previous_year} & month in H2].spend_usd.sum()",
        )
        marketing_efficiency[f"h2_spend_{current_year}_usd"] = n(
            round(h2_spend[current_year], 2), "channels.order",
            f"spend[year=={current_year} & month in H2].spend_usd.sum()",
        )
        marketing_efficiency[f"h2_revenue_growth_{current_year}_vs_{previous_year}_pct"] = n(
            self.halves_raw[f"h2_{current_year}_vs_h2_{previous_year}_pct"], "revenue.item_net_formula",
            f"(revenue[H2 {current_year}] / revenue[H2 {previous_year}] - 1) * 100",
        )

        adjusted_total = round(efficiency_raw[spike_year]["spend_usd"] - excess, 2)
        channel_raw = self.channel_annual_raw[spike_year][channel]
        channel_total_new = self.channel_totals_raw[spike_year]["total_new_customers"]
        adjusted_blended_cac = (
            round(adjusted_total / channel_total_new, 2) if channel_total_new else 0.0
        )
        adjusted_channel_spend = round(channel_raw["spend"] - excess, 2)
        adjusted_channel_cac = (
            round((channel_raw["spend"] - excess) / channel_raw["new"], 2) if channel_raw["new"] else 0.0
        )
        previous_spend = efficiency_raw[previous_year]["spend_usd"]
        spend_growth_reported = (
            round((efficiency_raw[spike_year]["spend_usd"] / previous_spend - 1) * 100, 1)
            if previous_spend else 0.0
        )
        spend_growth_adjusted = (
            round((adjusted_total / previous_spend - 1) * 100, 1) if previous_spend else 0.0
        )

        result = {
            f"{channel_slug}_{month_slug}_{spike_year}_spend_usd": n(
                round(spike_spend, 2), "anomalies.spend_spike",
                f"spend[channel=='{channel}' & month=='{month}'].spend_usd.sum()",
            ),
            f"{channel_slug}_{baseline_slug}_{spike_year}_median_usd": n(
                round(median, 2), "anomalies.spend_spike",
                f"median(spend[channel=='{channel}' & month in {baseline_months}])",
            ),
            f"{channel_slug}_{month_slug}_ratio_vs_median": n(
                round(spike_spend / median, 1) if median else None,
                "anomalies.spend_spike",
                f"spend[{month}] / median(baseline months) for channel=='{channel}'",
            ),
            f"{channel_slug}_{spike_year}_total_spend_usd": n(
                round(channel_year_total, 2), "anomalies.spend_spike",
                f"spend[channel=='{channel}' & year=={spike_year}].spend_usd.sum()",
            ),
            f"{channel_slug}_{spike_year}_excess_if_{month_slug}_normal": n(
                excess, "anomalies.spend_spike",
                f"spend[{month}] - median(baseline months) for channel=='{channel}'",
            ),
            f"{channel_slug}_share_of_{spike_year}_spend_pct": n(
                round(channel_year_total / (channel_year_total + other_year_total) * 100, 1)
                if (channel_year_total + other_year_total) else 0.0,
                "anomalies.spend_spike",
                f"spend[channel=='{channel}' & year=={spike_year}] / spend[year=={spike_year}] * 100",
            ),
            "bulk_orders_completed": n(
                int(len(bulk)), "revenue.bulk_threshold",
                f"completed orders[sum(item qty) >= {r['revenue']['bulk_threshold']}].count()",
            ),
            "bulk_revenue_usd": n(
                round(bulk_revenue, 2), "revenue.bulk_threshold",
                f"completed bulk orders.revenue_usd.sum()",
            ),
            "bulk_revenue_share_pct": n(
                round(bulk_revenue / total_revenue * 100, 1) if total_revenue else 0.0,
                "revenue.bulk_threshold",
                "bulk_revenue_usd / completed orders.revenue_usd.sum() * 100",
            ),
            "bulk_aov_usd": n(
                _mean_or_zero(bulk["revenue_usd"], 2), "revenue.bulk_threshold",
                "mean(revenue_usd) for completed bulk orders",
            ),
            "nonbulk_aov_usd": n(
                _mean_or_zero(nonbulk["revenue_usd"], 2), "revenue.bulk_threshold",
                "mean(revenue_usd) for completed non-bulk orders",
            ),
            "return_refund_rate_by_year_pct": return_by_year,
            f"adjusted_{spike_year}_spend_ex_anomaly_usd": n(
                adjusted_total, "anomalies.spend_spike",
                f"marketing_efficiency[{spike_year}].spend_usd - excess over baseline",
            ),
            f"adjusted_{spike_year}_blended_cac_usd": n(
                adjusted_blended_cac, "anomalies.spend_spike",
                f"adjusted_{spike_year}_spend / new_customers[{spike_year}]",
            ),
            f"{channel_slug}_adjusted_{spike_year}_spend_usd": n(
                adjusted_channel_spend, "anomalies.spend_spike",
                f"channel[{channel}] spend[{spike_year}] - excess over baseline",
            ),
            f"{channel_slug}_adjusted_{spike_year}_cac_usd": n(
                adjusted_channel_cac, "anomalies.spend_spike",
                f"adjusted channel spend[{spike_year}] / new_customers[{channel} & {spike_year}]",
            ),
            f"spend_growth_{spike_year}_reported_pct": n(
                spend_growth_reported, "anomalies.spend_spike",
                f"(spend[{spike_year}] / spend[{previous_year}] - 1) * 100",
            ),
            f"spend_growth_{spike_year}_ex_anomaly_pct": n(
                spend_growth_adjusted, "anomalies.spend_spike",
                f"(adjusted spend[{spike_year}] / spend[{previous_year}] - 1) * 100",
            ),
            "marketing_efficiency": marketing_efficiency,
        }
        spend_records = [
            {
                "channel": str(row.channel_norm),
                "month": str(row.month_norm),
                "spend_usd": float(row.amount_num or 0.0),
            }
            for row in spend[["channel_norm", "month_norm", "amount_num"]].itertuples(index=False)
        ]
        detector_report = analyze_anomalies(
            spend_records,
            [
                {"month": row["month"], "revenue_usd": row["revenue_usd"]}
                for row in self.monthly_raw
            ],
            [
                {"month": row["month"], "orders": row["orders"]}
                for row in self.monthly_raw
            ],
        )
        result["detector_report"] = _trace_numeric_tree(
            detector_report, n, "anomalies.detectors", "anomaly detectors", "anomalies.detectors"
        )
        return result

    def forecast(self) -> dict[str, Any]:
        r = self.rules
        n = self.n
        cfg = r["forecast"]
        quarter = int(cfg["quarter"])
        latest_year = int(cfg["latest_year"])
        previous_year = int(cfg["previous_year"])
        target_year = int(cfg["target_year"])
        tolerance = float(cfg["tolerance_pct"])
        monthly = {row["month"]: row["revenue_usd"] for row in self.monthly_raw}

        def quarter_sum(year: int, quarter_number: int) -> float:
            months = [
                f"{year}-{month:02d}"
                for month in range((quarter_number - 1) * 3 + 1, quarter_number * 3 + 1)
            ]
            return float(sum(monthly.get(month, 0.0) for month in months))

        q_latest = quarter_sum(latest_year, quarter)
        q4_previous = quarter_sum(previous_year, 4)
        q4_latest = quarter_sum(latest_year, 4)
        reference = q_latest * (q4_latest / q4_previous) if q4_previous else 0.0
        previous_annual = self.annual_raw.get(str(previous_year), {}).get("revenue_usd", 0.0)
        latest_annual = self.annual_raw.get(str(latest_year), {}).get("revenue_usd", 0.0)
        simple_yoy = q_latest * (latest_annual / previous_annual) if previous_annual else 0.0
        lower = round(reference * (1 - tolerance / 100), 2)
        upper = round(reference * (1 + tolerance / 100), 2)
        method = cfg["method"].format(
            simple_yoy=round(simple_yoy, 2),
            tolerance=f"{tolerance:g}",
        )
        quarter_key = f"q{quarter}_{target_year}"

        raw_timeseries = build_forecast_section(
            self.monthly_raw, target_year=target_year, quarter=quarter
        )
        timeseries = _trace_numeric_tree(
            raw_timeseries, n, "forecast.timeseries", "forecast module", "forecast.timeseries"
        )
        return {
            f"q{quarter}_{latest_year}_actual_usd": n(
                round(q_latest, 2), "revenue.item_net_formula",
                f"sum(revenue_usd for months Q{quarter} {latest_year} from monthly)",
            ),
            f"q4_{previous_year}_actual_usd": n(
                round(q4_previous, 2), "revenue.item_net_formula",
                f"sum(revenue_usd for months Q4 {previous_year} from monthly)",
            ),
            f"q4_{latest_year}_actual_usd": n(
                round(q4_latest, 2), "revenue.item_net_formula",
                f"sum(revenue_usd for months Q4 {latest_year} from monthly)",
            ),
            f"{quarter_key}_reference_usd": n(
                round(reference, 2), "forecast.quarter",
                f"Q{quarter} {latest_year} actual * (Q4 {latest_year} actual / Q4 {previous_year} actual)",
            ),
            f"{quarter_key}_simple_yoy_usd": n(
                round(simple_yoy, 2), "forecast.previous_year",
                f"Q{quarter} {latest_year} actual * (annual[{latest_year}].revenue_usd / annual[{previous_year}].revenue_usd)",
            ),
            "acceptance_range_usd": [
                n(
                    lower, "forecast.tolerance_pct",
                    f"Q{quarter} {target_year} reference * (1 - {tolerance:g}%)",
                ),
                n(
                    upper, "forecast.tolerance_pct",
                    f"Q{quarter} {target_year} reference * (1 + {tolerance:g}%)",
                ),
            ],
            "method": method,
            "timeseries": timeseries,
        }


def prepare_engine(
    tables: dict[str, pd.DataFrame],
    ruleset: str = DEFAULT_RULESET,
) -> tuple["_Engine", dict[str, Any], Path]:
    """Clean/prepare the rule engine without computing metrics (used by gates)."""
    rules, path = load_ruleset(ruleset)
    engine = _Engine(rules)
    engine.prepare(tables)
    return engine, rules, path


def compute_metrics(
    tables: dict[str, pd.DataFrame],
    ruleset: str = DEFAULT_RULESET,
) -> dict[str, Any]:
    """Compute all rule-driven metrics and their {rule, query, version} trace."""
    engine, rules, path = prepare_engine(tables, ruleset)
    metrics = {
        "revenue": engine.revenue(),
        "channels": engine.channels(),
        "retention": engine.retention(),
        "products": engine.products(),
        "discounts": engine.discounts(),
        "support": engine.support(),
        "anomalies": engine.anomalies(),
        "forecast": engine.forecast(),
    }
    rules_hash = hashlib.sha256(
        json.dumps(rules, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()
    return {
        "ruleset": rules["name"],
        "version": engine.version,
        "rules_hash": rules_hash,
        "rules_file": path.name,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "metrics": metrics,
        "values": unwrap_metrics(metrics),
    }


def run_job_metrics(job_data: dict[str, Any], ruleset: str = DEFAULT_RULESET) -> dict[str, Any]:
    """Rebuild a job's tables and compute the deterministic rule-driven metrics."""
    return compute_metrics(load_job_tables(job_data), ruleset)
