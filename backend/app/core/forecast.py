"""Deterministic time-series forecasting baselines for the forecast section.

Pure standard-library + NumPy implementation (no statsmodels) of three monthly
revenue baselines:

- seasonal naive (last year's same month),
- ETS(A,A,A): additive Holt-Winters with a small deterministic smoothing grid,
- linear trend + month-of-year seasonality (OLS with seasonal dummies).

Each method is evaluated with rolling-origin one-step backtests (WAPE/MAPE/MAE/
RMSE), and the best method by WAPE gets normal-approximation prediction
intervals scaled by horizon (residual standard deviation from the backtest).
"""

from __future__ import annotations

import math
import re
from typing import Any

import numpy as np

SEASON_LENGTH = 12
MIN_TRAIN_MONTHS = 24
INTERVAL_LEVELS = ((80, 1.2815515655), (95, 1.9599639845))
METHOD_KEYS = ("seasonal_naive", "ets", "linear_trend_seasonality")
METHOD_LABELS = {
    "seasonal_naive": "Seasonal naive",
    "ets": "ETS(A,A,A)",
    "linear_trend_seasonality": "Linear trend + seasonality",
}
_ETS_GRID = tuple(
    (alpha, beta, gamma)
    for alpha in (0.1, 0.3, 0.5, 0.7, 0.9)
    for beta in (0.02, 0.1, 0.25)
    for gamma in (0.05, 0.2, 0.4)
)


def _month_index(month: str) -> int:
    year, mon = month.split("-")
    return int(year) * 12 + int(mon) - 1


def _month_range(start: str, end: str) -> list[str]:
    first, last = _month_index(start), _month_index(end)
    return [f"{index // 12:04d}-{index % 12 + 1:02d}" for index in range(first, last + 1)]


def _parse_series(monthly: list[dict[str, Any]] | list[tuple[str, float]]) -> tuple[list[str], list[float]]:
    pairs: list[tuple[str, float]] = []
    for item in monthly or []:
        if isinstance(item, dict):
            month = item.get("month")
            value = item.get("revenue_usd", item.get("revenue"))
        else:
            month, value = item
        if month is None or value is None:
            continue
        month = str(month)[:7]
        if not re.fullmatch(r"\d{4}-\d{2}", month):
            continue
        pairs.append((month, float(value)))
    if not pairs:
        raise ValueError("monthly revenue history is required for forecasting")
    pairs.sort()
    indexed = dict(pairs)
    months = _month_range(pairs[0][0], pairs[-1][0])
    return months, [indexed.get(month, 0.0) for month in months]


def _target_months(target_year: int, quarter: int) -> list[str]:
    first = (int(quarter) - 1) * 3 + 1
    return [f"{int(target_year):04d}-{month:02d}" for month in range(first, first + 3)]


def _forecast_steps(months: list[str], target_months: list[str]) -> list[int]:
    last_index = _month_index(months[-1])
    steps = [_month_index(month) - last_index for month in target_months]
    if any(step <= 0 for step in steps):
        return list(range(1, len(target_months) + 1))
    return steps


def _clamp(value: float) -> float:
    return max(0.0, float(value))


# ---------------------------------------------------------------------------
# Baselines
# ---------------------------------------------------------------------------

def _seasonal_naive_forecast(values: list[float], steps: list[int], season_length: int) -> list[float]:
    n = len(values)
    if n >= season_length:
        return [
            _clamp(values[n - season_length + ((step - 1) % season_length)])
            for step in steps
        ]
    last = values[-1] if values else 0.0
    return [_clamp(last) for _ in steps]


def _ets_simulate(values: list[float], season_length: int, params: tuple[float, float, float]):
    alpha, beta, gamma = params
    n = len(values)
    if n < season_length:
        level = values[-1] if values else 0.0
        state = (level, 0.0, [0.0] * season_length)
        sse = sum((value - level) ** 2 for value in values)
        return sse, state

    first_season = values[:season_length]
    base = sum(first_season) / season_length
    if n >= 2 * season_length:
        second_mean = sum(values[season_length:2 * season_length]) / season_length
        trend = (second_mean - base) / season_length
    elif n > 1:
        trend = (values[-1] - values[0]) / (n - 1)
    else:
        trend = 0.0
    season = [value - base for value in first_season]
    level = base
    sse = 0.0
    for index, actual in enumerate(values):
        slot = index % season_length
        seasonal = season[slot]
        predicted = level + trend + seasonal
        error = actual - predicted
        sse += error * error
        new_level = level + trend + alpha * error
        new_trend = trend + beta * (new_level - level - trend)
        new_season = gamma * (actual - new_level) + (1 - gamma) * seasonal
        level, trend, season[slot] = new_level, new_trend, new_season
    return sse, (level, trend, season)


def _ets_fit(values: list[float], season_length: int) -> tuple[tuple[float, float, float], tuple]:
    best_params = _ETS_GRID[0]
    best_sse, best_state = _ets_simulate(values, season_length, best_params)
    for params in _ETS_GRID[1:]:
        sse, state = _ets_simulate(values, season_length, params)
        if sse < best_sse:
            best_params, best_sse, best_state = params, sse, state
    return best_params, best_state


def _ets_forecast(values: list[float], steps: list[int], season_length: int) -> tuple[list[float], tuple[float, float, float]]:
    params, (level, trend, season) = _ets_fit(values, season_length)
    n = len(values)
    forecasts = []
    for step in steps:
        if n < season_length:
            value = level
        else:
            value = level + step * trend + season[(n + step - 1) % season_length]
        forecasts.append(_clamp(value))
    return forecasts, params


def _linear_forecast(
    months: list[str],
    values: list[float],
    target_months: list[str],
    steps: list[int],
    season_length: int,
) -> tuple[list[float], float, float]:
    n = len(values)
    y = np.asarray(values, dtype=float)
    t = np.arange(n, dtype=float)
    if n < 3:
        mean = float(y.mean()) if n else 0.0
        return [_clamp(mean) for _ in target_months], 0.0, 0.0

    use_season = n >= 2 * season_length and season_length > 1
    if use_season:
        month_numbers = [int(month[5:7]) for month in months]
        design = np.zeros((n, season_length + 1), dtype=float)
        design[:, 0] = 1.0
        design[:, 1] = t
        for month_number in range(2, season_length + 1):
            design[:, month_number] = [1.0 if value == month_number else 0.0 for value in month_numbers]
        future = np.zeros((len(target_months), season_length + 1), dtype=float)
        for index, (month, step) in enumerate(zip(target_months, steps)):
            future[index, 0] = 1.0
            future[index, 1] = n + step - 1
            month_number = int(month[5:7])
            if month_number >= 2:
                future[index, month_number] = 1.0
    else:
        design = np.column_stack([np.ones(n, dtype=float), t])
        future = np.column_stack([
            np.ones(len(target_months), dtype=float),
            np.asarray([n + step - 1 for step in steps], dtype=float),
        ])

    coefficients, *_ = np.linalg.lstsq(design, y, rcond=None)
    fitted = design @ coefficients
    residual_ss = float(np.sum((y - fitted) ** 2))
    total_ss = float(np.sum((y - y.mean()) ** 2))
    r2 = 1.0 - residual_ss / total_ss if total_ss > 0 else 0.0
    predictions = future @ coefficients
    slope = float(coefficients[1])
    return [_clamp(value) for value in predictions], slope, r2


# ---------------------------------------------------------------------------
# Backtesting + intervals
# ---------------------------------------------------------------------------

def _error_metrics(actuals: list[float], predictions: list[float]) -> dict[str, Any]:
    errors = [actual - pred for actual, pred in zip(actuals, predictions)]
    abs_errors = [abs(error) for error in errors]
    total_actual = sum(abs(actual) for actual in actuals)
    nonzero = [(abs_error, abs(actual)) for abs_error, actual in zip(abs_errors, actuals) if abs(actual) > 1e-9]
    wape = sum(abs_errors) / total_actual * 100 if total_actual > 0 else None
    mape = (
        sum(abs_error / actual for abs_error, actual in nonzero) / len(nonzero) * 100
        if nonzero
        else None
    )
    return {
        "wape_pct": round(wape, 2) if wape is not None else None,
        "mape_pct": round(mape, 2) if mape is not None else None,
        "mae_usd": round(sum(abs_errors) / len(abs_errors), 2) if abs_errors else None,
        "rmse_usd": round(math.sqrt(sum(error * error for error in errors) / len(errors)), 2) if errors else None,
        "folds": len(errors),
        "mape_nonzero_folds": len(nonzero),
    }


def _min_train_months(n: int, season_length: int) -> int:
    if n >= 2 * season_length + 2:
        return 2 * season_length
    if n > season_length + 1:
        return max(season_length + 1, n - max(2, n // 3))
    return max(2, n - 1)


def _backtest(
    months: list[str],
    values: list[float],
    min_train: int,
    season_length: int,
) -> tuple[dict[str, Any], dict[str, list[float]]]:
    actuals: list[float] = []
    predictions: dict[str, list[float]] = {key: [] for key in METHOD_KEYS}
    for origin_end in range(min_train - 1, len(values) - 1):
        target_index = origin_end + 1
        train_values = values[:target_index]
        train_months = months[:target_index]
        target_month = months[target_index]
        actuals.append(values[target_index])
        predictions["seasonal_naive"].append(
            _seasonal_naive_forecast(train_values, [1], season_length)[0]
        )
        ets_prediction, _ = _ets_forecast(train_values, [1], season_length)
        predictions["ets"].append(ets_prediction[0])
        linear_prediction, _, _ = _linear_forecast(
            train_months, train_values, [target_month], [1], season_length
        )
        predictions["linear_trend_seasonality"].append(linear_prediction[0])

    metrics = {
        key: _error_metrics(actuals, predictions[key])
        for key in METHOD_KEYS
    }
    residuals = {
        key: [actual - pred for actual, pred in zip(actuals, predictions[key])]
        for key in METHOD_KEYS
    }
    return metrics, residuals


def _residual_std(residuals: list[float]) -> float:
    if len(residuals) > 1:
        return math.sqrt(sum(error * error for error in residuals) / (len(residuals) - 1))
    return abs(residuals[0]) if residuals else 0.0


def _interval_levels(
    forecast_months: list[str],
    point_predictions: list[float],
    steps: list[int],
    residuals: list[float],
) -> list[dict[str, Any]]:
    sigma = _residual_std(residuals)
    total_forecast = float(sum(point_predictions))
    total_step_variance = float(sum(steps))
    levels = []
    for level_pct, z_value in INTERVAL_LEVELS:
        monthly = []
        for month, prediction, step in zip(forecast_months, point_predictions, steps):
            half_width = z_value * sigma * math.sqrt(step)
            monthly.append({
                "month": month,
                "forecast_usd": round(prediction, 2),
                "lower_usd": round(_clamp(prediction - half_width), 2),
                "upper_usd": round(prediction + half_width, 2),
            })
        total_half_width = z_value * sigma * math.sqrt(total_step_variance)
        levels.append({
            "level_pct": level_pct,
            "z": round(z_value, 4),
            "lower_usd": round(_clamp(total_forecast - total_half_width), 2),
            "upper_usd": round(total_forecast + total_half_width, 2),
            "monthly": monthly,
        })
    return levels


def build_forecast_section(
    monthly: list[dict[str, Any]] | list[tuple[str, float]],
    *,
    target_year: int = 2026,
    quarter: int = 1,
    season_length: int = SEASON_LENGTH,
) -> dict[str, Any]:
    """Fit baselines, backtest them and return the Q1 forecast section data."""
    months, values = _parse_series(monthly)
    target_months = _target_months(target_year, quarter)
    steps = _forecast_steps(months, target_months)
    min_train = _min_train_months(len(values), season_length)

    naive_forecast = _seasonal_naive_forecast(values, steps, season_length)
    ets_forecast, ets_params = _ets_forecast(values, steps, season_length)
    linear_forecast, slope, r2 = _linear_forecast(
        months, values, target_months, steps, season_length
    )
    forecast_by_method = {
        "seasonal_naive": naive_forecast,
        "ets": ets_forecast,
        "linear_trend_seasonality": linear_forecast,
    }

    metrics, residuals = _backtest(months, values, min_train, season_length)
    scored = [
        (key, metrics[key]["wape_pct"])
        for key in METHOD_KEYS
        if metrics[key]["wape_pct"] is not None
    ]
    best_method = min(scored, key=lambda item: item[1])[0] if scored else METHOD_KEYS[0]
    selected_forecast = forecast_by_method[best_method]
    selected_total = round(sum(selected_forecast), 2)

    methods: dict[str, Any] = {}
    for key in METHOD_KEYS:
        predictions = forecast_by_method[key]
        item: dict[str, Any] = {
            "label": METHOD_LABELS[key],
            "forecast_usd": round(sum(predictions), 2),
            "monthly": [
                {"month": month, "revenue_usd": round(prediction, 2)}
                for month, prediction in zip(target_months, predictions)
            ],
        }
        if key == "ets":
            item["params"] = {
                "alpha": round(ets_params[0], 2),
                "beta": round(ets_params[1], 2),
                "gamma": round(ets_params[2], 2),
            }
        elif key == "linear_trend_seasonality":
            item["slope_usd_per_month"] = round(slope, 2)
            item["r2"] = round(r2, 4)
        methods[key] = item

    interval_residuals = residuals[best_method]
    levels = _interval_levels(target_months, selected_forecast, steps, interval_residuals)
    return {
        "target": {
            "label": f"Q{int(quarter)} {int(target_year)}",
            "year": int(target_year),
            "quarter": int(quarter),
            "months": target_months,
        },
        "history": {
            "months": len(months),
            "start": months[0],
            "end": months[-1],
            "total_revenue_usd": round(sum(values), 2),
        },
        "methods": methods,
        "backtest": {
            "method": "rolling-origin one-step-ahead monthly backtest",
            "min_train_months": min_train,
            "horizon_months": 1,
            "folds": len(residuals[best_method]),
            "metrics": metrics,
            "best_method": best_method,
        },
        "prediction_interval": {
            "method": best_method,
            "methodology": (
                "normal approximation: forecast +/- z * residual std * sqrt(horizon), "
                "residual std from rolling one-step backtest errors"
            ),
            "residual_std_usd": round(_residual_std(interval_residuals), 2),
            "levels": levels,
        },
        "selected": {
            "method": best_method,
            "label": METHOD_LABELS[best_method],
            "forecast_usd": selected_total,
            "wape_pct": metrics[best_method]["wape_pct"],
            "mape_pct": metrics[best_method]["mape_pct"],
        },
    }