"""Structured-output grader: compare pipeline JSON against ground truth tasks."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

MISSING = object()
_EPS = 1e-9
_EXACT_ABS = 1e-6


def extract_value(structured: dict[str, Any], spec: dict[str, Any]) -> Any:
    """Resolve a task (or LangSmith example input) against structured output."""
    current: Any = structured
    for segment in spec.get("path") or []:
        if isinstance(segment, int):
            if not isinstance(current, list) or segment < 0 or segment >= len(current):
                return MISSING
            current = current[segment]
        else:
            if not isinstance(current, dict) or segment not in current:
                return MISSING
            current = current[segment]

    kind = spec.get("kind")
    if kind in ("set", "top_n"):
        if not isinstance(current, list):
            return MISSING
        key = spec.get("key")
        if key is None:
            return list(current)
        if not all(isinstance(row, dict) for row in current):
            return MISSING
        return [row.get(key) for row in current]

    if kind == "table_cell":
        if not isinstance(current, list):
            return MISSING
        lookup = spec.get("lookup") or {}
        key = lookup.get("key")
        value = lookup.get("value")
        row = next(
            (
                item
                for item in current
                if isinstance(item, dict) and item.get(key) == value
            ),
            None,
        )
        if row is None:
            return MISSING
        field = spec.get("field")
        if field not in row:
            return MISSING
        return row[field]

    return current


def _numeric_outcome(kind: str, task: dict[str, Any], actual: Any, expected: Any) -> dict[str, Any]:
    if isinstance(actual, bool) or not isinstance(actual, (int, float)):
        return {
            "passed": False,
            "score": 0.0,
            "reason": f"expected number {expected!r}, got {type(actual).__name__} {actual!r}",
        }
    expected_value = float(expected)
    actual_value = float(actual)
    difference = abs(actual_value - expected_value)
    if kind == "tolerance":
        relative = float(task.get("tolerance", 0.05))
        allowed = _EPS if expected_value == 0 else abs(expected_value) * relative + _EPS
    else:
        allowed = _EXACT_ABS + abs(expected_value) * 1e-9
    passed = difference <= allowed
    if passed:
        reason = "ok"
    else:
        reason = (
            f"expected {expected}, got {actual} "
            f"(diff {difference:.6g}, allowed {allowed:.6g})"
        )
    return {"passed": passed, "score": 1.0 if passed else 0.0, "reason": reason}


def compare_task(task: dict[str, Any], actual: Any) -> dict[str, Any]:
    """Score one extracted actual value against a task (or example output spec)."""
    kind = task.get("kind", "numeric_exact")
    expected = task.get("expected")

    if actual is MISSING:
        return {"passed": False, "score": 0.0, "reason": "missing value"}

    if kind in ("numeric_exact", "tolerance"):
        return _numeric_outcome(kind, task, actual, expected)

    if kind == "table_cell":
        if expected is None:
            passed = actual is None
            return {
                "passed": passed,
                "score": 1.0 if passed else 0.0,
                "reason": "ok" if passed else f"expected null, got {actual!r}",
            }
        if isinstance(expected, bool):
            passed = actual is expected
            return {"passed": passed, "score": 1.0 if passed else 0.0, "reason": "ok" if passed else f"expected {expected!r}, got {actual!r}"}
        if isinstance(expected, (int, float)):
            return _numeric_outcome("numeric_exact", task, actual, expected)
        passed = isinstance(actual, str) and actual == expected
        return {"passed": passed, "score": 1.0 if passed else 0.0, "reason": "ok" if passed else f"expected {expected!r}, got {actual!r}"}

    if kind == "set":
        if not isinstance(actual, list):
            return {"passed": False, "score": 0.0, "reason": f"expected a list, got {type(actual).__name__}"}
        expected_set = set(expected or [])
        try:
            actual_set = set(actual)
        except TypeError:
            return {"passed": False, "score": 0.0, "reason": "expected hashable list values"}
        passed = actual_set == expected_set
        if passed:
            reason = "ok"
        else:
            missing = sorted(expected_set - actual_set, key=str)
            extra = sorted(actual_set - expected_set, key=str)
            reason = f"missing={missing[:5]} extra={extra[:5]}"
        return {"passed": passed, "score": 1.0 if passed else 0.0, "reason": reason}

    if kind == "top_n":
        if not isinstance(actual, list):
            return {"passed": False, "score": 0.0, "reason": f"expected a list, got {type(actual).__name__}"}
        expected_list = list(expected or [])
        actual_list = list(actual)
        if not expected_list:
            passed = not actual_list
            return {"passed": passed, "score": 1.0 if passed else 0.0, "reason": "ok" if passed else "expected empty list"}
        matched_positions = sum(1 for left, right in zip(expected_list, actual_list) if left == right)
        score = matched_positions / len(expected_list)
        passed = actual_list == expected_list
        if passed:
            reason = "ok"
        else:
            try:
                overlap = len(set(expected_list) & set(actual_list))
            except TypeError:
                overlap = sum(1 for item in actual_list if item in expected_list)
            reason = (
                f"order/content mismatch: {matched_positions}/{len(expected_list)} at same rank, "
                f"overlap={overlap}/{len(expected_list)}"
            )
        return {"passed": passed, "score": score, "reason": reason}

    return {"passed": False, "score": 0.0, "reason": f"unknown task kind: {kind}"}


def _bucket(results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    passed = sum(1 for result in results if result.get("passed"))
    score = round(sum(float(result.get("score", 0.0)) for result in results) / total, 6) if total else 0.0
    return {"total": total, "passed": passed, "failed": total - passed, "score": score}


def summarize_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "overall": _bucket(results),
        "by_kind": {},
        "by_section": {},
    }
    for group_key, target_key in (("kind", "by_kind"), ("section", "by_section")):
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for result in results:
            groups[str(result.get(group_key))].append(result)
        summary[target_key] = {
            name: _bucket(items) for name, items in sorted(groups.items())
        }
    return summary


def grade_structured(structured: dict[str, Any], tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """Score structured pipeline output (JSON-shaped dict) against derived tasks."""
    results: list[dict[str, Any]] = []
    for task in tasks:
        actual = extract_value(structured, task)
        outcome = compare_task(task, actual)
        results.append({
            "id": task["id"],
            "kind": task["kind"],
            "section": task["section"],
            "passed": outcome["passed"],
            "score": outcome["score"],
            "expected": task.get("expected"),
            "actual": None if actual is MISSING else actual,
            "reason": outcome["reason"],
        })
    return {"summary": summarize_results(results), "results": results}
