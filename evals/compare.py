"""Compare two stored evaluation runs across prompt/model/code versions."""

from __future__ import annotations

from typing import Any

_VERSION_KEYS = (
    "prompt_version",
    "model",
    "code_version",
    "ruleset",
    "rules_hash",
    "dq_version",
    "dataset_hash",
)


def _group_delta(baseline: dict[str, Any], candidate: dict[str, Any], key: str) -> dict[str, Any]:
    base_group = baseline.get(key) or {}
    cand_group = candidate.get(key) or {}
    names = sorted(set(base_group) | set(cand_group))
    out: dict[str, Any] = {}
    for name in names:
        left = base_group.get(name) or {}
        right = cand_group.get(name) or {}
        left_score = float(left.get("score", 0.0))
        right_score = float(right.get("score", 0.0))
        out[name] = {
            "baseline_score": left_score,
            "candidate_score": right_score,
            "delta": round(right_score - left_score, 6),
            "baseline_passed": left.get("passed", 0),
            "candidate_passed": right.get("passed", 0),
        }
    return out


def compare_runs(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Summarise score deltas, version changes and pass/fail transitions."""
    base_summary = baseline.get("summary") or {}
    cand_summary = candidate.get("summary") or {}
    base_overall = base_summary.get("overall") or {}
    cand_overall = cand_summary.get("overall") or {}

    base_versions = baseline.get("versions") or {}
    cand_versions = candidate.get("versions") or {}
    versions = {
        key: {
            "baseline": base_versions.get(key),
            "candidate": cand_versions.get(key),
            "changed": base_versions.get(key) != cand_versions.get(key),
        }
        for key in _VERSION_KEYS
    }

    base_map = {
        item["id"]: item
        for item in baseline.get("results") or []
        if isinstance(item, dict) and "id" in item
    }
    cand_map = {
        item["id"]: item
        for item in candidate.get("results") or []
        if isinstance(item, dict) and "id" in item
    }
    improved: list[dict[str, Any]] = []
    regressed: list[dict[str, Any]] = []
    for task_id in sorted(set(base_map) & set(cand_map)):
        left = base_map[task_id]
        right = cand_map[task_id]
        left_passed = bool(left.get("passed"))
        right_passed = bool(right.get("passed"))
        if left_passed == right_passed:
            continue
        entry = {
            "id": task_id,
            "section": right.get("section"),
            "kind": right.get("kind"),
            "expected": right.get("expected"),
            "baseline_actual": left.get("actual"),
            "candidate_actual": right.get("actual"),
        }
        (improved if right_passed else regressed).append(entry)

    base_score = float(base_overall.get("score", 0.0))
    cand_score = float(cand_overall.get("score", 0.0))
    return {
        "baseline": {
            "run_id": baseline.get("run_id"),
            "tag": baseline.get("tag"),
            "versions": base_versions,
        },
        "candidate": {
            "run_id": candidate.get("run_id"),
            "tag": candidate.get("tag"),
            "versions": cand_versions,
        },
        "versions": versions,
        "overall": {
            "baseline_score": base_score,
            "candidate_score": cand_score,
            "delta": round(cand_score - base_score, 6),
            "baseline_passed": base_overall.get("passed", 0),
            "candidate_passed": cand_overall.get("passed", 0),
            "total": cand_overall.get("total", 0),
        },
        "by_kind": _group_delta(base_summary, cand_summary, "by_kind"),
        "by_section": _group_delta(base_summary, cand_summary, "by_section"),
        "improved": improved,
        "regressed": regressed,
        "added_tasks": sorted(set(cand_map) - set(base_map)),
        "removed_tasks": sorted(set(base_map) - set(cand_map)),
    }
