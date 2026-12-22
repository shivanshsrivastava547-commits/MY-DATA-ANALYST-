"""Deterministic data-quality profiler.

Code counts every issue on the uploaded tables; the LLM layer only explains
the structured findings. Same data + same rules => same report.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from app.core.multi_table import _is_key_name, _key_values, logical_table_name

DQ_VERSION = "v1"
SAMPLE_LIMIT = 5

_MISSING_TOKENS = {"", "na", "n/a", "null", "none", "nan"}
_AMOUNT_HINTS = ("price", "amount", "cost", "fee", "revenue", "spend", "balance", "salary")
_NONPOSITIVE_HINTS = ("price", "cost", "rate")
_PERCENT_HINTS = ("discount", "percent", "pct")
_FLAG_COLUMNS = {"active", "is_active", "enabled", "is_enabled", "valid", "is_valid"}
_DATE_NAME = re.compile(r"(^|_)(date|time|month)(_|$)|_at$")
_DATE_PATTERNS = (
    (re.compile(r"^\d{4}-\d{2}-\d{2}"), "YYYY-MM-DD"),
    (re.compile(r"^\d{4}/\d{2}/\d{2}"), "YYYY/MM/DD"),
    (re.compile(r"^\d{1,2}\s+[A-Za-z]{3,}\s+\d{4}"), "DD Mon YYYY"),
    (re.compile(r"^[A-Za-z]{3,}\s+\d{1,2},?\s+\d{4}"), "Mon DD, YYYY"),
    (re.compile(r"^\d{4}-\d{2}$"), "YYYY-MM"),
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _missing_mask(series: pd.Series) -> pd.Series:
    mask = series.isna()
    if pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series):
        text = series.astype("string").str.strip().str.lower()
        mask = mask | text.isin(_MISSING_TOKENS).fillna(False)
    return mask


def _clean_value(value: Any) -> Any:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(value, "item"):
        return value.item()
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value) if not isinstance(value, (str, int, float, bool)) else value


def _samples(values: Any) -> list[Any]:
    out: list[Any] = []
    for value in values:
        if len(out) >= SAMPLE_LIMIT:
            break
        cleaned = _clean_value(value)
        if cleaned not in (None, ""):
            out.append(cleaned)
    return out


def _severity(issue: str, pct: float) -> str:
    if issue == "missing_values":
        return "high" if pct >= 80 else "medium" if pct >= 20 else "low"
    return "high" if pct >= 5 else "medium" if pct >= 0.5 else "low"


def _issue(
    issue: str,
    category: str,
    table: str,
    column: str | None,
    count: int,
    rows: int,
    *,
    details: dict[str, Any] | None = None,
    samples: list[Any] | None = None,
    fix: str = "",
    severity: str | None = None,
) -> dict[str, Any]:
    pct = round(100 * count / rows, 2) if rows else 0.0
    return {
        "issue": issue,
        "category": category,
        "table": table,
        "column": column,
        "count": int(count),
        "pct_of_rows": pct,
        "severity": severity or _severity(issue, pct),
        "details": details or {},
        "samples": samples or [],
        "suggested_fix": fix,
    }


def _normalized_key_values(series: pd.Series, column: str) -> pd.Series:
    if "email" in str(column).lower():
        return series.astype(str).str.strip().str.lower()
    return _key_values(series)


def _date_format(value: str) -> str:
    for pattern, label in _DATE_PATTERNS:
        if pattern.match(value):
            return label
    return "other"


def _is_date_column(column: str, series: pd.Series, missing: pd.Series) -> bool:
    if _DATE_NAME.search(str(column).lower()):
        return True
    if _is_key_name(column) or pd.api.types.is_numeric_dtype(series) or pd.api.types.is_bool_dtype(series):
        return False
    values = series[~missing].astype(str).str.strip()
    sample = values.head(50)
    if len(sample) < 5 or sample.str.contains(r"[-/:]").mean() < 0.8:
        return False
    parsed = pd.to_datetime(sample, format="mixed", errors="coerce")
    return float(parsed.notna().mean()) >= 0.8


def _audit_dates(table: str, column: str, series: pd.Series, missing: pd.Series, rows: int, issues: list):
    if pd.api.types.is_datetime64_any_dtype(series):
        return
    cleaned = series.where(~missing, None)
    parsed = pd.to_datetime(cleaned, format="mixed", errors="coerce")
    invalid_mask = parsed.isna()
    invalid = int(invalid_mask.sum())
    if invalid:
        bad = series[invalid_mask].map(
            lambda v: "blank" if pd.isna(v) or str(v).strip() == "" else str(v)
        )
        issues.append(_issue(
            "invalid_dates", "dates", table, column, invalid, rows,
            details={"missing": int(missing.sum()), "unparseable": invalid - int(missing.sum())},
            samples=_samples(bad),
            fix="Repair or exclude unparseable dates before time-based analysis",
        ))

    values = series[~missing & ~invalid_mask].astype(str).str.strip()
    counts: Counter[str] = Counter()
    examples: dict[str, str] = {}
    for value in values:
        fmt = _date_format(value)
        if fmt == "other":
            continue
        counts[fmt] += 1
        examples.setdefault(fmt, value)
    if len(counts) >= 2:
        dominant = counts.most_common(1)[0][0]
        non_dominant = sum(count for fmt, count in counts.items() if fmt != dominant)
        issues.append(_issue(
            "mixed_date_formats", "dates", table, column, non_dominant, rows,
            details={"formats": dict(counts.most_common())},
            samples=[f"{fmt}: {examples[fmt]}" for fmt in counts],
            fix="Parse all date formats explicitly before comparisons or sorting",
        ))


def _audit_numeric(table: str, column: str, series: pd.Series, missing: pd.Series, rows: int, issues: list):
    name = str(column).lower()
    non_missing = series[~missing]
    missing_count = int(missing.sum())

    if pd.api.types.is_bool_dtype(series):
        if name in _FLAG_COLUMNS:
            false_count = int((~series.fillna(True)).sum())
            if false_count:
                issues.append(_issue(
                    "false_flag_rows", "flags", table, column, false_count, rows,
                    samples=[False],
                    fix="Confirm whether false/inactive rows should be excluded from analysis",
                    severity="low",
                ))
        return

    is_quantity = any(hint in name for hint in ("quantity", "qty", "units"))
    is_price_like = any(hint in name for hint in _NONPOSITIVE_HINTS)
    is_amount_like = any(hint in name for hint in _AMOUNT_HINTS)
    is_percent = any(hint in name for hint in _PERCENT_HINTS)

    if is_quantity or is_price_like:
        nonpositive = int((non_missing <= 0).sum())
        bad = nonpositive + missing_count
        if bad:
            bad_values = non_missing[non_missing <= 0]
            issues.append(_issue(
                "nonpositive_or_missing", "types", table, column, bad, rows,
                details={"nonpositive": nonpositive, "missing": missing_count},
                samples=_samples(bad_values) or ["blank"],
                fix="Treat non-positive or blank values as invalid for calculations",
            ))

    if is_amount_like and not is_price_like:
        negative = int((non_missing < 0).sum())
        if negative:
            issues.append(_issue(
                "negative_values", "types", table, column, negative, rows,
                samples=_samples(non_missing[non_missing < 0]),
                fix="Confirm negative values are credits/refunds or correct them",
            ))

    if is_percent:
        out_of_range = non_missing[(non_missing < 0) | (non_missing > 100)]
        if len(out_of_range):
            issues.append(_issue(
                "out_of_range_percent", "types", table, column, len(out_of_range), rows,
                details={"valid_range": [0, 100]},
                samples=_samples(out_of_range),
                fix="Clamp or correct percentages outside 0-100",
            ))

    if name in {"age", "age_years", "customer_age"} or name.endswith("_age"):
        for sentinel in (999, 0):
            sentinel_count = int((non_missing == sentinel).sum())
            if sentinel_count:
                issues.append(_issue(
                    "sentinel_value", "sentinels", table, column, sentinel_count, rows,
                    details={"sentinel": sentinel},
                    samples=[sentinel],
                    fix=f"Treat {sentinel} as missing before averaging or modeling",
                ))


def _audit_categories(table: str, column: str, series: pd.Series, missing: pd.Series, rows: int, issues: list):
    values = series[~missing].astype(str).str.strip()
    if len(values) == 0:
        return
    raw_count = int(values.nunique())
    if raw_count < 2 or raw_count > 100:
        return
    normalized = values.str.lower().str.replace(r"\s+", " ", regex=True)
    normalized_count = int(normalized.nunique())
    if raw_count <= normalized_count:
        return

    frame = pd.DataFrame({"raw": values, "norm": normalized})
    canonical = frame.groupby("norm")["raw"].agg(lambda grouped: grouped.value_counts().idxmax())
    affected = int((frame["raw"] != frame["norm"].map(canonical)).sum())
    variant_groups = [
        (norm, sorted(group["raw"].unique().tolist()))
        for norm, group in frame.groupby("norm")
        if group["raw"].nunique() > 1
    ]
    issues.append(_issue(
        "inconsistent_labels", "categories", table, column, affected, rows,
        details={
            "raw_values": raw_count,
            "normalized_values": normalized_count,
            "variant_groups": len(variant_groups),
            "values": sorted(values.unique().tolist())[:30],
        },
        samples=[f"{' | '.join(variants)}" for _, variants in variant_groups[:SAMPLE_LIMIT]],
        fix="Normalize case/whitespace and map aliases to canonical labels",
    ))


def _audit_table(
    table: str,
    df: pd.DataFrame,
    issues: list[dict[str, Any]],
    fk_columns: set[tuple[str, str]],
):
    rows = len(df)
    if rows == 0:
        issues.append(_issue(
            "empty_table", "schema", table, None, 1, 0,
            fix="Check the source file or ETL; the table has no rows",
            severity="high",
        ))
        return

    duplicate_rows = int(df.duplicated().sum())
    if duplicate_rows:
        issues.append(_issue(
            "duplicate_rows", "duplicates", table, None, duplicate_rows, rows,
            fix="Remove exact duplicate rows before aggregation",
        ))

    for raw_column in df.columns:
        column = str(raw_column)
        series = df[raw_column]
        missing = _missing_mask(series)
        missing_count = int(missing.sum())
        non_missing = rows - missing_count

        if missing_count:
            issues.append(_issue(
                "missing_values", "missing", table, column, missing_count, rows,
                details={"non_null": non_missing},
                fix="Decide per column whether to fill, drop, or keep missing values",
            ))

        if non_missing > 0 and series[~missing].nunique(dropna=True) <= 1:
            issues.append(_issue(
                "constant_column", "schema", table, column, non_missing, rows,
                samples=_samples(series[~missing].unique()),
                fix="Drop constant columns; they carry no analytical signal",
                severity="low",
            ))

        if _is_key_name(column) and (table, column) not in fk_columns:
            keys = _normalized_key_values(series[~missing], column)
            # Only near-unique, well-populated columns can be business keys;
            # repeated codes such as promo_code are attributes, not keys.
            if len(keys) and len(keys) / rows >= 0.95:
                duplicate_keys = len(keys) - int(keys.nunique())
                if duplicate_keys and keys.nunique() / len(keys) >= 0.95:
                    counts = keys.value_counts()
                    duplicates = counts[counts > 1]
                    issues.append(_issue(
                        "duplicate_key", "duplicates", table, column, duplicate_keys, rows,
                        details={
                            "unique_values": int(keys.nunique()),
                            "total_non_null": int(len(keys)),
                            "distinct_duplicated_keys": int(duplicates.size),
                        },
                        samples=_samples(duplicates.index),
                        fix="Deduplicate on the business key and map references to the kept key",
                    ))

        if _is_date_column(column, series, missing):
            _audit_dates(table, column, series, missing, rows, issues)
        elif pd.api.types.is_numeric_dtype(series) or pd.api.types.is_bool_dtype(series):
            _audit_numeric(table, column, series, missing, rows, issues)
        else:
            _audit_categories(table, column, series, missing, rows, issues)


def _audit_relationships(tables: dict[str, pd.DataFrame], relationships: list[dict], issues: list):
    for rel in relationships or []:
        if rel.get("confirmed") is False:
            continue
        src_table, src_col = rel.get("from_table"), rel.get("from_column")
        dst_table, dst_col = rel.get("to_table"), rel.get("to_column")
        if src_table not in tables or dst_table not in tables:
            continue
        src_df, dst_df = tables[src_table], tables[dst_table]
        if src_col not in src_df.columns or dst_col not in dst_df.columns:
            continue

        src_missing = _missing_mask(src_df[src_col])
        keys = _normalized_key_values(src_df.loc[~src_missing, src_col], src_col)
        if keys.empty:
            continue
        targets = set(_normalized_key_values(dst_df[dst_col], dst_col).drop_duplicates())
        orphan_mask = ~keys.isin(targets)
        orphan_count = int(orphan_mask.sum())
        if orphan_count:
            counts = keys[orphan_mask].value_counts()
            issues.append(_issue(
                "orphan_reference", "referential_integrity", src_table, src_col, orphan_count, len(src_df),
                details={
                    "target_table": dst_table,
                    "target_column": dst_col,
                    "distinct_orphan_values": int(counts.size),
                },
                samples=_samples(counts.index),
                fix=f"Map or exclude keys missing from {dst_table}.{dst_col}",
            ))


def run_dq(tables: dict[str, pd.DataFrame], relationships: list[dict] | None = None) -> dict[str, Any]:
    """Run all deterministic checks on the given tables and relationships."""
    relations = relationships or []
    fk_columns = {
        (rel.get("from_table"), rel.get("from_column"))
        for rel in relations
        if rel.get("confirmed") is not False
    }
    issues: list[dict[str, Any]] = []
    table_summaries: list[dict[str, Any]] = []
    frames: dict[str, pd.DataFrame] = {}
    for name, raw in tables.items():
        df = raw if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
        frames[str(name)] = df
        table_summaries.append({"name": str(name), "rows": len(df), "columns": len(df.columns)})
        _audit_table(str(name), df, issues, fk_columns)
    _audit_relationships(frames, relations, issues)

    issues.sort(key=lambda item: (
        {"high": 0, "medium": 1, "low": 2}[item["severity"]],
        -item["count"],
        item["table"],
        str(item["column"] or ""),
        item["issue"],
    ))
    return {
        "version": DQ_VERSION,
        "generated_at": _now_iso(),
        "tables": table_summaries,
        "summary": {
            "tables": len(table_summaries),
            "issues": len(issues),
            "by_severity": dict(Counter(issue["severity"] for issue in issues)),
            "by_category": dict(Counter(issue["category"] for issue in issues)),
            "by_table": dict(Counter(issue["table"] for issue in issues)),
        },
        "issues": issues,
    }


def load_job_tables(job_data: dict[str, Any]) -> dict[str, pd.DataFrame]:
    """Rebuild dataframes from a job's data payload (multi-table or legacy)."""
    if not isinstance(job_data, dict):
        return {}

    def to_frame(raw: Any) -> pd.DataFrame | None:
        if isinstance(raw, pd.DataFrame):
            df = raw
        elif isinstance(raw, dict):
            df = pd.DataFrame.from_dict(raw)
        elif isinstance(raw, list):
            df = pd.DataFrame(raw)
        else:
            return None
        df.columns = [str(col) for col in df.columns]
        return df

    registry = job_data.get("tables")
    if isinstance(registry, dict):
        tables: dict[str, pd.DataFrame] = {}
        for name, meta in registry.items():
            raw = job_data.get("data") if meta.get("primary") else meta.get("data")
            df = to_frame(raw)
            if df is not None:
                tables[str(name)] = df
        return tables

    df = to_frame(job_data.get("data"))
    if df is None:
        return {}
    filename = job_data.get("filename")
    return {logical_table_name(filename) if filename else "table": df}


def build_dq_report(job_data: dict[str, Any]) -> dict[str, Any]:
    """Build a DQ report for a stored job data payload."""
    tables = load_job_tables(job_data)
    relationships = job_data.get("relationships") if isinstance(job_data, dict) else None
    return run_dq(tables, relationships)
