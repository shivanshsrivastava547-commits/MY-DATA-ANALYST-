"""Deterministic anomaly detectors and reusable bulk-order rule.

Three independent detectors run on time-ordered series:

- robust z-score: (value - median) / (1.4826 * MAD)
- IQR fences: values outside [Q1 - k*IQR, Q3 + k*IQR]
- STL-style residual: classical additive decomposition (centered rolling-mean
  trend + month-of-year median seasonal) with robust z-scores on residuals

Spend series are evaluated per channel (catching the TikTok Nov-2025 case) and
monthly revenue / completed-order series are evaluated for outliers. A value
is reported when at least one detector flags it, with every detector's score
kept for auditability.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

Z_THRESHOLD = 3.5
STL_Z_THRESHOLD = 3.5
IQR_K = 1.5
DETECTOR_NAMES = ("robust_z", "iqr", "stl_residual")


def _finite(values: list[Any]) -> np.ndarray:
    numbers = []
    for value in values:
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = 0.0
        numbers.append(number if np.isfinite(number) else 0.0)
    return np.asarray(numbers, dtype=float)


def _robust_location_scale(values: np.ndarray) -> tuple[float, float]:
    if values.size == 0:
        return 0.0, 1.0
    median = float(np.median(values))
    mad = float(np.median(np.abs(values - median)))
    if mad > 1e-9:
        return median, 1.4826 * mad
    std = float(np.std(values))
    if std > 1e-9:
        return median, std
    return median, 1.0


def robust_z_detect(values: list[Any], *, threshold: float = Z_THRESHOLD) -> dict[str, Any]:
    """Flag values whose robust z-score exceeds ``threshold``."""
    array = _finite(values)
    median, scale = _robust_location_scale(array)
    scores = (array - median) / scale if array.size else np.asarray([], dtype=float)
    flags = np.abs(scores) >= float(threshold) if scores.size else np.asarray([], dtype=bool)
    return {
        "scores": scores.tolist(),
        "flags": flags.tolist(),
        "median": round(median, 4),
        "scale": round(scale, 4),
        "threshold": float(threshold),
    }


def iqr_detect(values: list[Any], *, k: float = IQR_K) -> dict[str, Any]:
    """Flag values outside Tukey fences (``k`` * IQR beyond quartiles)."""
    array = _finite(values)
    if not array.size:
        return {"lower": 0.0, "upper": 0.0, "flags": [], "k": float(k)}
    q1, q3 = np.percentile(array, [25, 75])
    iqr = float(q3 - q1)
    lower = float(q1 - k * iqr)
    upper = float(q3 + k * iqr)
    flags = (array < lower) | (array > upper)
    return {
        "lower": round(lower, 4),
        "upper": round(upper, 4),
        "flags": flags.tolist(),
        "k": float(k),
    }


def stl_residual_detect(
    values: list[Any],
    *,
    labels: list[str] | None = None,
    season_length: int = 12,
    threshold: float = STL_Z_THRESHOLD,
) -> dict[str, Any]:
    """Flag outliers in STL-style additive-decomposition residuals."""
    array = _finite(values)
    n = len(array)
    if n < 4:
        return {
            "scores": [0.0] * n,
            "flags": [False] * n,
            "residuals": [0.0] * n,
            "threshold": float(threshold),
        }
    series = pd.Series(array, dtype=float)
    window = min(season_length, max(3, n // 3))
    trend = series.rolling(window=window, center=True, min_periods=1).mean()
    detrended = series - trend
    if labels is not None and len(labels) == n:
        periods = pd.Index([str(label)[5:7] for label in labels])
        seasonal = detrended.groupby(periods).transform("mean")
    elif n >= 2 * season_length:
        seasonal = detrended.groupby(pd.Index(range(n)) % season_length).transform("mean")
    else:
        seasonal = pd.Series(0.0, index=detrended.index)
    residual = (detrended - seasonal).to_numpy(dtype=float)
    median, scale = _robust_location_scale(residual)
    # With only a few seasonal cycles the residual MAD can be tiny; floor the
    # scale at half the residual standard deviation to avoid over-flagging.
    scale = max(scale, 0.5 * float(np.std(residual)), 1e-9)
    scores = (residual - median) / scale if residual.size else np.asarray([], dtype=float)
    flags = np.abs(scores) >= float(threshold) if scores.size else np.asarray([], dtype=bool)
    return {
        "scores": scores.tolist(),
        "flags": flags.tolist(),
        "residuals": residual.tolist(),
        "threshold": float(threshold),
    }


def detect_series(
    labels: list[str],
    values: list[Any],
    *,
    z_threshold: float = Z_THRESHOLD,
    stl_threshold: float = STL_Z_THRESHOLD,
    iqr_k: float = IQR_K,
) -> list[dict[str, Any]]:
    """Run all three detectors on one series and return flagged points."""
    array = _finite(values)
    robust = robust_z_detect(array, threshold=z_threshold)
    iqr = iqr_detect(array, k=iqr_k)
    stl = stl_residual_detect(array, labels=labels, threshold=stl_threshold)
    median = robust["median"]
    anomalies: list[dict[str, Any]] = []
    for index, label in enumerate(labels):
        methods = []
        if robust["flags"][index]:
            methods.append("robust_z")
        if iqr["flags"][index]:
            methods.append("iqr")
        if stl["flags"][index]:
            methods.append("stl_residual")
        if not methods:
            continue
        value = float(array[index])
        anomalies.append({
            "label": label,
            "value": round(value, 2),
            "methods": methods,
            "direction": "spike" if value > median else "drop",
            "robust_z": round(float(robust["scores"][index]), 2),
            "stl_residual_z": round(float(stl["scores"][index]), 2),
            "iqr_bounds": [round(iqr["lower"], 2), round(iqr["upper"], 2)],
        })
    return anomalies


def _month_range(start: str, end: str) -> list[str]:
    first_year, first_month = int(start[:4]), int(start[5:7])
    last_year, last_month = int(end[:4]), int(end[5:7])
    first = first_year * 12 + first_month - 1
    last = last_year * 12 + last_month - 1
    return [f"{index // 12:04d}-{index % 12 + 1:02d}" for index in range(first, last + 1)]


def analyze_spend_series(spend_records: list[dict[str, Any]]) -> dict[str, Any]:
    """Detect per-channel monthly spend spikes/drops."""
    if not spend_records:
        return {"anomalies": [], "channels": 0, "months": 0}
    frame = pd.DataFrame(spend_records)
    for column in ("channel", "month", "spend_usd"):
        if column not in frame.columns:
            return {"anomalies": [], "channels": 0, "months": 0}
    frame["month"] = frame["month"].astype(str).str[:7]
    frame["channel"] = frame["channel"].astype(str)
    frame["spend_usd"] = pd.to_numeric(frame["spend_usd"], errors="coerce").fillna(0.0)
    grouped = frame.groupby(["channel", "month"])["spend_usd"].sum()
    all_months = _month_range(str(frame["month"].min()), str(frame["month"].max()))
    anomalies: list[dict[str, Any]] = []
    for channel in sorted(frame["channel"].unique()):
        series = grouped.loc[channel].reindex(all_months).fillna(0.0)
        for item in detect_series(all_months, series.tolist()):
            anomalies.append({"channel": channel, "month": item["label"], **{
                key: value for key, value in item.items() if key != "label"
            }})
    anomalies.sort(key=lambda item: (-abs(item["robust_z"]), item["channel"], item["month"]))
    return {"anomalies": anomalies, "channels": int(frame["channel"].nunique()), "months": len(all_months)}


def analyze_series_outliers(rows: list[dict[str, Any]], value_key: str) -> dict[str, Any]:
    """Detect outliers on a monthly series like revenue or completed orders."""
    if not rows:
        return {"anomalies": [], "months": 0}
    ordered = sorted(rows, key=lambda item: str(item.get("month")))
    labels = [str(item.get("month")) for item in ordered]
    values = [item.get(value_key, 0.0) for item in ordered]
    return {"anomalies": detect_series(labels, values), "months": len(ordered)}


def analyze_anomalies(
    spend_records: list[dict[str, Any]],
    monthly_revenue: list[dict[str, Any]],
    monthly_orders: list[dict[str, Any]],
) -> dict[str, Any]:
    """Complete detector report for spend spikes and revenue/order outliers."""
    spend = analyze_spend_series(spend_records)
    revenue = analyze_series_outliers(monthly_revenue, "revenue_usd")
    orders = analyze_series_outliers(monthly_orders, "orders")
    detector_counts = {name: 0 for name in DETECTOR_NAMES}
    for item in spend["anomalies"] + revenue["anomalies"] + orders["anomalies"]:
        for method in item.get("methods") or []:
            detector_counts[method] = detector_counts.get(method, 0) + 1
    return {
        "detectors": list(DETECTOR_NAMES),
        "thresholds": {
            "robust_z": Z_THRESHOLD,
            "iqr_k": IQR_K,
            "stl_residual_z": STL_Z_THRESHOLD,
        },
        "spend_anomalies": spend["anomalies"],
        "revenue_outliers": revenue["anomalies"],
        "order_outliers": orders["anomalies"],
        "summary": {
            "spend_anomalies": len(spend["anomalies"]),
            "revenue_outliers": len(revenue["anomalies"]),
            "order_outliers": len(orders["anomalies"]),
            "detector_counts": detector_counts,
            "channels_checked": spend["channels"],
            "months_checked": spend["months"],
        },
    }


# ---------------------------------------------------------------------------
# Reusable bulk-order rule
# ---------------------------------------------------------------------------

def order_quantity_totals(item_order_ids: pd.Series, quantities: pd.Series) -> pd.Series:
    """Sum item quantities per order id (reusable bulk-order building block)."""
    frame = pd.DataFrame({
        "order_id": pd.Series(item_order_ids).values,
        "qty": pd.to_numeric(pd.Series(quantities), errors="coerce").fillna(0.0).values,
    })
    return frame.groupby("order_id")["qty"].sum()


def apply_bulk_order_rule(
    order_ids: pd.Series,
    item_order_ids: pd.Series,
    quantities: pd.Series,
    threshold: float = 20.0,
) -> tuple[pd.Series, pd.Series]:
    """Return (total_qty per order, is_bulk flag) for the configured threshold."""
    totals = order_quantity_totals(item_order_ids, quantities)
    total_qty = pd.Series(order_ids).map(totals).fillna(0.0)
    return total_qty, total_qty >= float(threshold)


def is_bulk_order(total_quantity: float | int | None, threshold: float = 20.0) -> bool:
    """Single-order helper for the bulk rule."""
    return float(total_quantity or 0) >= float(threshold)