"""Optional LangSmith dataset/experiment wiring for the eval harness.

The local grader is the source of truth; when explicitly enabled, the same
derived tasks are uploaded as a LangSmith dataset (one example per check) and
an experiment is evaluated with the same comparison logic, so LangSmith shows
per-check feedback next to the existing pipeline traces.
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Callable

from .grader import MISSING, compare_task, extract_value

EXAMPLE_SPEC_KEYS = ("kind", "path", "lookup", "field", "key", "tolerance", "top_n")


def _task_hash(task: dict[str, Any]) -> str:
    payload = {key: task.get(key) for key in (*EXAMPLE_SPEC_KEYS, "expected")}
    blob = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


def _example_payload(task: dict[str, Any]) -> dict[str, Any]:
    inputs: dict[str, Any] = {
        "task_id": task["id"],
        "kind": task["kind"],
        "path": task["path"],
        "section": task["section"],
    }
    for key in ("lookup", "field", "key"):
        if task.get(key) is not None:
            inputs[key] = task[key]

    outputs: dict[str, Any] = {
        "task_id": task["id"],
        "kind": task["kind"],
        "expected": task.get("expected"),
    }
    for key in ("tolerance", "top_n"):
        if task.get(key) is not None:
            outputs[key] = task[key]

    return {
        "inputs": inputs,
        "outputs": outputs,
        "metadata": {
            "task_id": task["id"],
            "section": task["section"],
            "kind": task["kind"],
            "spec_hash": _task_hash(task),
        },
    }


def get_client():
    """Return a LangSmith client when an API key is configured, else None."""
    try:
        from langsmith import Client
        from app.core.config import settings
    except Exception:
        return None
    api_key = os.getenv("LANGSMITH_API_KEY") or getattr(settings, "LANGSMITH_API_KEY", "")
    if not api_key:
        return None
    endpoint = os.getenv("LANGSMITH_ENDPOINT") or getattr(settings, "LANGSMITH_ENDPOINT", "")
    kwargs: dict[str, Any] = {"api_key": api_key}
    if endpoint:
        kwargs["api_url"] = endpoint
    return Client(**kwargs)


def sync_dataset(
    tasks: list[dict[str, Any]],
    dataset_name: str,
    client: Any,
) -> dict[str, Any]:
    """Create/update a LangSmith dataset with one example per eval task."""
    exists = bool(client.has_dataset(dataset_name=dataset_name))
    existing: dict[str | None, str | None] = {}
    if exists:
        for example in client.list_examples(dataset_name=dataset_name):
            metadata = getattr(example, "metadata", None) or {}
            existing[metadata.get("task_id")] = metadata.get("spec_hash")

    desired = {task["id"]: _task_hash(task) for task in tasks}
    recreated = False
    if existing and existing != desired:
        client.delete_dataset(dataset_name=dataset_name)
        exists = False
        existing = {}
        recreated = True

    created = not exists
    if created:
        client.create_dataset(
            dataset_name,
            description="Derived Harbor & Hearth benchmark checks from ground_truth.json",
            metadata={"task_count": len(tasks), "grader": "evals.grader"},
        )

    to_upload = [
        _example_payload(task)
        for task in tasks
        if task["id"] not in existing
    ]
    if to_upload:
        client.create_examples(dataset_name=dataset_name, examples=to_upload)

    return {
        "dataset": dataset_name,
        "created": created,
        "recreated": recreated,
        "uploaded": len(to_upload),
        "total": len(tasks),
    }


def run_experiment(
    structured: dict[str, Any],
    tasks: list[dict[str, Any]],
    dataset_name: str,
    experiment_prefix: str,
    metadata: dict[str, Any] | None = None,
    client: Any = None,
    evaluate_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Run a LangSmith experiment whose target resolves tasks from cached output."""
    task_by_id = {task["id"]: task for task in tasks}

    def target(inputs: dict[str, Any]) -> dict[str, Any]:
        actual = extract_value(structured, inputs)
        if actual is MISSING:
            return {"found": False, "value": None}
        return {"found": True, "value": actual}

    def evaluator(run: Any, example: Any) -> dict[str, Any]:
        spec = getattr(example, "outputs", None) or {}
        task = task_by_id.get(spec.get("task_id")) or spec
        outputs = getattr(run, "outputs", None) or {}
        actual = outputs.get("value") if outputs.get("found", False) else MISSING
        outcome = compare_task(task, actual)
        return {
            "key": task.get("kind", "score"),
            "score": outcome["score"],
            "comment": outcome["reason"][:500],
        }

    if evaluate_fn is None:
        from langsmith.evaluation import evaluate as evaluate_fn

    results = evaluate_fn(
        target,
        data=dataset_name,
        evaluators=[evaluator],
        experiment_prefix=experiment_prefix,
        metadata=metadata or {},
        client=client,
    )
    info: dict[str, Any] = {
        "dataset": dataset_name,
        "experiment_prefix": experiment_prefix,
    }
    for attr in ("experiment_name", "experiment_id", "experiment_url"):
        value = getattr(results, attr, None)
        if value is not None:
            info[attr] = str(value)
    if isinstance(results, dict):
        for key in ("experiment_name", "experiment_id", "experiment_url"):
            if results.get(key) is not None:
                info[key] = str(results[key])
    return info


def run_langsmith(
    structured: dict[str, Any],
    tasks: list[dict[str, Any]],
    *,
    dataset_name: str,
    experiment_prefix: str,
    metadata: dict[str, Any] | None = None,
    client: Any = None,
    evaluate_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Sync the dataset and run an experiment, or skip when not configured."""
    client = client or get_client()
    if client is None:
        return {
            "status": "skipped",
            "reason": "LANGSMITH_API_KEY is not configured",
        }
    sync = sync_dataset(tasks, dataset_name, client)
    experiment = run_experiment(
        structured,
        tasks,
        dataset_name,
        experiment_prefix,
        metadata=metadata,
        client=client,
        evaluate_fn=evaluate_fn,
    )
    return {"status": "ok", "sync": sync, "experiment": experiment}
