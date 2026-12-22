"""Derive graded eval tasks from ground_truth.json and EXPECTED_ANALYSIS.md.

Task kinds:
- numeric_exact: scalar metrics (revenue, counts, shares) checked exactly
- tolerance: DQ counts checked within +/-5% (read from EXPECTED_ANALYSIS.md)
- set: unordered key sets for list tables (categories, channels, months, ...)
- top_n: ordered top/bottom lists (top products, promo codes, top months, ...)
- table_cell: individual row/field cells in keyed list tables
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

TOP_N_TABLES = {
    "revenue.top_months",
    "products.top_products",
    "products.bottom_margin_products",
    "discounts.top_promo_codes",
}

_SECTION_HEADINGS = {
    "products.top_products": "5.1 Top products",
    "products.categories": "5.2 Category performance",
    "products.bottom_margin_products": "5.4 Bottom margin products",
    "discounts.top_promo_codes": "6.3 Top promo codes",
}


def _table_rows(lines: list[str], heading: str) -> int | None:
    """Count markdown data rows in the table under a heading."""
    start = next(
        (
            index
            for index, line in enumerate(lines)
            if line.lstrip().startswith("#") and heading.lower() in line.lower()
        ),
        None,
    )
    if start is None:
        return None
    rows = 0
    header_seen = False
    for line in lines[start + 1:]:
        stripped = line.strip()
        if stripped.startswith("#"):
            break
        if stripped.startswith("|"):
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if not header_seen:
                header_seen = True
                continue
            if all(set(cell) <= set("-: ") for cell in cells):
                continue
            rows += 1
        elif header_seen and stripped:
            break
    return rows or None


def load_expectations(expected_md_path: str | Path) -> dict[str, Any]:
    """Parse tolerances and top-N sizes stated in EXPECTED_ANALYSIS.md."""
    text = Path(expected_md_path).read_text(encoding="utf-8")
    lines = text.splitlines()

    dq_line = next(
        (
            line
            for line in lines
            if "at least" in line.lower()
            and "issues" in line.lower()
            and "within" in line.lower()
        ),
        "",
    )
    min_match = re.search(r"at least\s+(\d+)\s+of\s+these\s+(\d+)\s+issues", dq_line, re.I)
    tol_match = re.search(r"within\s*[^0-9]{0,3}(\d+(?:\.\d+)?)\s*%", dq_line)

    forecast_line = next(
        (line for line in lines if "acceptance range" in line.lower()),
        "",
    )
    forecast_match = re.search(
        r"(?:\+/-|\u00b1|\ufffd)\s*(\d+(?:\.\d+)?)\s*%",
        forecast_line,
    )
    if forecast_match is None:
        forecast_match = re.search(r"\+/-(\d+(?:\.\d+)?)%", forecast_line)

    top_n: dict[str, int] = {}
    for table_id, heading in _SECTION_HEADINGS.items():
        size = _table_rows(lines, heading)
        if size is not None:
            top_n[table_id] = size
    months_match = re.search(r"Top\s+(\d+)\s+revenue months", text, re.I)
    if months_match:
        top_n["revenue.top_months"] = int(months_match.group(1))

    return {
        "dq_tolerance_pct": float(tol_match.group(1)) if tol_match else 5.0,
        "dq_min_issues": int(min_match.group(1)) if min_match else 6,
        "dq_total_issues": int(min_match.group(2)) if min_match else 10,
        "forecast_tolerance_pct": float(forecast_match.group(1)) if forecast_match else None,
        "top_n": top_n,
    }


def derive_tasks(
    ground_truth_path: str | Path,
    expected_md_path: str | Path,
) -> list[dict[str, Any]]:
    """Build the ordered list of grader tasks for the benchmark answer key."""
    ground_truth = json.loads(Path(ground_truth_path).read_text(encoding="utf-8"))
    expectations = load_expectations(expected_md_path)
    dq_tolerance = expectations["dq_tolerance_pct"] / 100.0
    tasks: list[dict[str, Any]] = []

    def add_scalar(section, kind, out_path, value, tolerance=None):
        task = {
            "id": ".".join(str(part) for part in out_path),
            "section": section,
            "kind": kind,
            "path": list(out_path),
            "expected": value,
            "source": "ground_truth.json",
        }
        if tolerance is not None:
            task["tolerance"] = tolerance
            task["source"] = "ground_truth.json+EXPECTED_ANALYSIS.md"
        tasks.append(task)

    def walk(node: Any, gt_path: tuple, out_path: list, section: str, tolerance: float | None = None):
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, gt_path + (key,), out_path + [key], section, tolerance)
            return

        if isinstance(node, list):
            if not node:
                return
            if all(isinstance(row, dict) and row for row in node):
                table_id = ".".join(gt_path)
                key_field = next(iter(node[0]))
                is_top_n = table_id in TOP_N_TABLES
                size = expectations["top_n"].get(table_id) if is_top_n else None
                rows = node[:size] if size else node
                expected_keys = [row[key_field] for row in rows]
                task = {
                    "id": f"{'.'.join(str(part) for part in out_path)}.{'top_n' if is_top_n else 'set'}",
                    "section": section,
                    "kind": "top_n" if is_top_n else "set",
                    "path": list(out_path),
                    "key": key_field,
                    "expected": expected_keys,
                    "source": "ground_truth.json" + ("+EXPECTED_ANALYSIS.md" if is_top_n else ""),
                }
                if is_top_n:
                    task["top_n"] = len(expected_keys)
                tasks.append(task)

                for row in rows:
                    key_value = row[key_field]
                    for field, value in row.items():
                        if field == key_field:
                            continue
                        if not (
                            value is None
                            or isinstance(value, str)
                            or (isinstance(value, (int, float)) and not isinstance(value, bool))
                        ):
                            continue
                        tasks.append({
                            "id": f"{'.'.join(str(part) for part in out_path)}[{key_value}].{field}",
                            "section": section,
                            "kind": "table_cell",
                            "path": list(out_path),
                            "lookup": {"key": key_field, "value": key_value},
                            "field": field,
                            "expected": value,
                            "source": "ground_truth.json",
                        })
                return

            if all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in node):
                for index, value in enumerate(node):
                    add_scalar(section, "numeric_exact", out_path + [index], value)
            return

        if isinstance(node, bool):
            return
        if isinstance(node, (int, float)):
            kind = "tolerance" if tolerance is not None else "numeric_exact"
            add_scalar(section, kind, out_path, node, tolerance)
            return
        # Prose strings (method/definition descriptions) are intentionally not graded.

    walk(ground_truth.get("dq", {}), (), ["dq"], "dq", dq_tolerance)
    for section, value in ground_truth.items():
        if section == "dq":
            continue
        walk(value, (section,), ["metrics", section], section, None)
    return tasks
