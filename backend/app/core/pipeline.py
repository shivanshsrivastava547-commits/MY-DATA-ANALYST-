"""Explicit resumable stage DAG for the deterministic job pipeline.

Stages:
    upload -> profile -> clean -> validate -> compute
    compute -> charts -> narrative
    compute -> forecast
    charts + narrative + forecast -> report

Each stage persists its status, output summary, cache key and attempts to
``<JOBS_DIR>/pipeline_<job_id>.json`` after it runs, so an interrupted or
failed run resumes from the first incomplete stage. Completed stages are
skipped when their cache key matches; the key includes the stage name, a
fingerprint of the job data payload, the ruleset hash and the model version.
Long runs are dispatched through the existing Celery app
(``app.core.pipeline.run_job_pipeline``, queue ``pipeline``); with the
configured eager mode ``.delay(...).get()`` returns the completed state.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import Any

from app.celery_app import celery_app
from app.core import job_manager_file as jm
from app.core import metric_engine, observability
from app.core import storage as table_storage
from app.core.dq_engine import build_dq_report, load_job_tables
from app.core.report_builder import (
    build_report,
    build_structured_output,
    export_report,
    iter_charts,
)
from app.core.validation import ValidationGateError, run_validation_gates

STAGE_ORDER = (
    "upload", "profile", "clean", "validate", "compute",
    "charts", "narrative", "forecast", "report",
)
STAGE_DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "upload": (),
    "profile": ("upload",),
    "clean": ("profile",),
    "validate": ("clean",),
    "compute": ("validate",),
    "charts": ("compute",),
    "narrative": ("charts",),
    "forecast": ("compute",),
    "report": ("charts", "narrative", "forecast"),
}

_STATE_LOCK = threading.RLock()


class PipelineJobNotFound(ValueError):
    """Raised when the pipeline is asked to run for a missing job."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _state_path(job_id: str) -> Path:
    return Path(jm.JOBS_DIR) / f"pipeline_{job_id}.json"


def _load_state(job_id: str) -> dict[str, Any] | None:
    path = _state_path(job_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _save_state(job_id: str, state: dict[str, Any]) -> None:
    path = _state_path(job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state, indent=2, ensure_ascii=False, default=str)
    with _STATE_LOCK:
        temp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            temp.write_text(payload, encoding="utf-8")
            os.replace(temp, path)
        except OSError:
            try:
                path.write_text(payload, encoding="utf-8")
            finally:
                try:
                    if temp.exists():
                        temp.unlink()
                except OSError:
                    pass


def get_pipeline_status(job_id: str) -> dict[str, Any] | None:
    """Return the persisted pipeline state for a job (None if never run)."""
    return _load_state(job_id)


def _default_model_version() -> str:
    try:
        from app.core.llm import get_llm_model, get_llm_provider

        return f"{get_llm_provider()}:{get_llm_model()}"
    except Exception:
        return "deterministic"


def _data_fingerprint(job_data: dict[str, Any]) -> str:
    encoded = json.dumps(
        job_data, sort_keys=True, default=str, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def _rules_fingerprint(rules: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(rules, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def _stage_cache_key(stage: str, data_fp: str, rules_hash: str, model_version: str) -> str:
    raw = f"{stage}|{data_fp}|{rules_hash}|{model_version}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def _prepared_engine(ctx: dict[str, Any]) -> Any:
    if ctx.get("_engine") is None:
        engine, _, _ = metric_engine.prepare_engine(ctx["tables"], ctx["ruleset"])
        ctx["_engine"] = engine
    return ctx["_engine"]


def _ensure_report(ctx: dict[str, Any]) -> dict[str, Any]:
    if ctx.get("_report") is not None:
        return ctx["_report"]
    job = jm.get_job(ctx["job_id"]) or ctx.get("job") or {}
    dq_report = ctx.get("dq_report") or job.get("dq")
    metrics_report = ctx.get("metrics_report") or job.get("metrics")
    if not isinstance(dq_report, dict) or not isinstance(metrics_report, dict):
        raise RuntimeError("profile/compute stage output is missing")
    ctx["dq_report"] = dq_report
    ctx["metrics_report"] = metrics_report
    structured = build_structured_output(ctx["job_data"], dq_report, metrics_report)
    ctx["_report"] = build_report(structured)
    return ctx["_report"]


# ---------------------------------------------------------------------------
# Stage runners
# ---------------------------------------------------------------------------

def _stage_upload(ctx: dict[str, Any]) -> dict[str, Any]:
    tables = ctx["tables"]
    if not tables:
        raise ValueError("No readable tables found in job data")
    return {
        "filename": ctx["job_data"].get("filename"),
        "primary_table": ctx["job_data"].get("primary_table"),
        "tables": sorted(tables),
        "table_count": len(tables),
        "rows": int(sum(len(frame) for frame in tables.values())),
    }


def _stage_profile(ctx: dict[str, Any]) -> dict[str, Any]:
    report = build_dq_report(ctx["job_data"])
    ctx["dq_report"] = report
    jm.save_job_dq(ctx["job_id"], report)
    return {
        "tables": len(report.get("tables") or []),
        "issues": len(report.get("issues") or []),
        "summary": report.get("summary") or {},
    }


def _stage_clean(ctx: dict[str, Any]) -> dict[str, Any]:
    engine = _prepared_engine(ctx)
    orders = engine.orders
    intermediates = table_storage.save_intermediates(
        ctx["job_id"],
        "clean",
        {
            "orders": orders[[
                column for column in (
                    "id", "order_dt", "month", "status", "customer_mapped",
                    "is_orphan", "revenue_usd", "total_qty", "is_bulk",
                ) if column in orders.columns
            ]],
            "items": engine.items[[
                column for column in (
                    "order_id", "product_id", "order_dt", "status", "qty",
                    "price", "discount", "net_usd",
                ) if column in engine.items.columns
            ]],
            "tickets": engine.tickets[[
                column for column in (
                    "created_dt", "issue_norm", "priority_norm", "status_norm",
                    "res", "csat_num",
                ) if column in engine.tickets.columns
            ]],
        },
        base_dir=jm.JOBS_DIR,
    )
    return {
        "orders_after_cleaning": int(len(orders)),
        "completed_orders": int(orders["status"].isin(ctx["rules"]["statuses"]["revenue"]).sum()),
        "items_after_cleaning": int(len(engine.items)),
        "valid_customers": int(len(engine.valid_customer_ids)),
        "tickets_rows": int(len(engine.tickets)),
        "orphan_orders": int(orders["is_orphan"].sum()),
        "remaining_duplicate_order_ids": int(orders["id"].duplicated().sum()),
        "intermediates": intermediates,
    }


def _stage_validate(ctx: dict[str, Any]) -> dict[str, Any]:
    report = run_validation_gates(engine=_prepared_engine(ctx))
    if not report["passed"]:
        raise ValidationGateError(report)
    return report


def _stage_compute(ctx: dict[str, Any]) -> dict[str, Any]:
    report = metric_engine.compute_metrics(ctx["tables"], ctx["ruleset"])
    ctx["metrics_report"] = report
    jm.save_job_metrics(ctx["job_id"], report)
    values = report.get("values") or {}
    annual = (values.get("revenue") or {}).get("annual") or {}
    year_keys = sorted(str(key) for key in annual if str(key).isdigit())
    latest_year = year_keys[-1] if year_keys else None
    metrics_hash = hashlib.sha256(
        json.dumps(values, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:16]
    return {
        "ruleset": report.get("ruleset"),
        "version": report.get("version"),
        "rules_hash": report.get("rules_hash"),
        "sections": sorted(values.keys()),
        "metrics_hash": metrics_hash,
        "latest_year": latest_year,
        "latest_revenue_usd": (annual.get(latest_year) or {}).get("revenue_usd") if latest_year else None,
    }


def _stage_charts(ctx: dict[str, Any]) -> dict[str, Any]:
    report = _ensure_report(ctx)
    charts = [
        {"id": chart.get("id"), "title": chart.get("title"), "chart_type": chart.get("chart_type")}
        for chart in iter_charts(report)
    ]
    return {"count": len(charts), "chart_ids": [chart["id"] for chart in charts], "charts": charts}


def _stage_narrative(ctx: dict[str, Any]) -> dict[str, Any]:
    report = _ensure_report(ctx)
    sections = report.get("sections") or []
    lines = []
    for section in sections:
        texts = []
        for block in section.get("blocks") or []:
            if block.get("type") == "paragraph":
                texts.append(str(block.get("text") or ""))
            elif block.get("type") == "bullets":
                texts.extend(str(item) for item in block.get("items") or [])
        if texts:
            lines.append(f"{section.get('title')}: {texts[0]}")
    summary = "\n".join(lines)
    return {
        "source": "deterministic",
        "sections": len(sections),
        "chars": len(summary),
        "summary": summary[:4000],
    }


def _stage_forecast(ctx: dict[str, Any]) -> dict[str, Any]:
    report = _ensure_report(ctx)
    forecast = (report.get("metrics") or {}).get("forecast") or {}
    timeseries = forecast.get("timeseries") or {}
    selected = timeseries.get("selected") or {}
    levels = (timeseries.get("prediction_interval") or {}).get("levels") or []
    return {
        "selected_method": selected.get("method"),
        "forecast_usd": selected.get("forecast_usd"),
        "reference_usd": forecast.get("q1_2026_reference_usd"),
        "wape_pct": selected.get("wape_pct"),
        "mape_pct": selected.get("mape_pct"),
        "intervals": [
            {
                "level_pct": level.get("level_pct"),
                "lower_usd": level.get("lower_usd"),
                "upper_usd": level.get("upper_usd"),
            }
            for level in levels
        ],
    }


def _stage_report(ctx: dict[str, Any]) -> dict[str, Any]:
    report = _ensure_report(ctx)
    out_dir = Path(jm.JOBS_DIR) / "reports" / ctx["job_id"]
    artifacts = export_report(report, out_dir, stem="analyst_report")
    meta = {
        "generated_at": report.get("generated_at"),
        "sections": [section.get("id") for section in report.get("sections") or []],
        "tables": sum(
            1 for section in report.get("sections") or []
            for block in section.get("blocks") or [] if block.get("type") == "table"
        ),
        "charts": len(list(iter_charts(report))),
        "artifacts": artifacts,
    }
    jm.save_job_report(ctx["job_id"], meta)
    return meta


_STAGE_RUNNERS = {
    "upload": _stage_upload,
    "profile": _stage_profile,
    "clean": _stage_clean,
    "validate": _stage_validate,
    "compute": _stage_compute,
    "charts": _stage_charts,
    "narrative": _stage_narrative,
    "forecast": _stage_forecast,
    "report": _stage_report,
}
STAGE_RUNNERS = _STAGE_RUNNERS


# ---------------------------------------------------------------------------
# Orchestrator + Celery task
# ---------------------------------------------------------------------------

def run_pipeline(
    job_id: str,
    ruleset: str = metric_engine.DEFAULT_RULESET,
    model_version: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Run/resume the stage DAG for a job and return the persisted state."""
    job = jm.get_job(job_id)
    if not job or not isinstance(job.get("data"), dict):
        raise PipelineJobNotFound(f"Job not found: {job_id}")
    ruleset = ruleset or metric_engine.DEFAULT_RULESET
    rules, _ = metric_engine.load_ruleset(ruleset)
    model = (model_version or _default_model_version()).strip() or "deterministic"
    rules_hash = _rules_fingerprint(rules)
    data_fp = _data_fingerprint(job["data"])
    tables = load_job_tables(job["data"])

    prior = _load_state(job_id) or {}
    prior_stages = prior.get("stages") if isinstance(prior.get("stages"), dict) else {}
    run_started = perf_counter()
    started_at = _now()
    state: dict[str, Any] = {
        "version": 1,
        "job_id": job_id,
        "ruleset": ruleset,
        "rules_version": f"{rules.get('name')}@{rules.get('version')}",
        "rules_hash": rules_hash,
        "model_version": model,
        "data_fingerprint": data_fp,
        "status": "running",
        "started_at": started_at,
        "updated_at": started_at,
        "finished_at": None,
        "order": list(STAGE_ORDER),
        "dependencies": {stage: list(STAGE_DEPENDENCIES[stage]) for stage in STAGE_ORDER},
        "stages": {},
    }

    ctx: dict[str, Any] = {
        "job_id": job_id,
        "job": job,
        "job_data": job["data"],
        "tables": tables,
        "ruleset": ruleset,
        "rules": rules,
        "rules_hash": rules_hash,
        "model_version": model,
        "dq_report": job.get("dq") if isinstance(job.get("dq"), dict) else None,
        "metrics_report": job.get("metrics") if isinstance(job.get("metrics"), dict) else None,
        "_engine": None,
        "_report": None,
    }

    for stage in STAGE_ORDER:
        key = _stage_cache_key(stage, data_fp, rules_hash, model)
        previous = prior_stages.get(stage)
        if (
            not force
            and isinstance(previous, dict)
            and previous.get("status") == "completed"
            and previous.get("cache_key") == key
        ):
            state["stages"][stage] = {**previous, "cached": True}
            state["updated_at"] = _now()
            _save_state(job_id, state)
            observability.record_stage(stage, 0.0, "completed", job_id=job_id, cached=True)
            continue

        blocked = [
            dependency
            for dependency in STAGE_DEPENDENCIES[stage]
            if (state["stages"].get(dependency) or {}).get("status") != "completed"
        ]
        if blocked:
            state["stages"][stage] = {
                "status": "blocked",
                "cache_key": key,
                "duration_ms": 0.0,
                "attempts": int((previous or {}).get("attempts", 0) or 0),
                "cached": False,
                "error": f"upstream not completed: {', '.join(blocked)}",
                "output": None,
            }
            state["updated_at"] = _now()
            _save_state(job_id, state)
            observability.record_stage(
                stage, 0.0, "blocked", job_id=job_id, error=state["stages"][stage]["error"]
            )
            continue

        attempts = int((previous or {}).get("attempts", 0) or 0) + 1
        started = perf_counter()
        try:
            output = _STAGE_RUNNERS[stage](ctx)
            duration_ms = round((perf_counter() - started) * 1000, 1)
            entry = {
                "status": "completed",
                "cache_key": key,
                "duration_ms": duration_ms,
                "attempts": attempts,
                "cached": False,
                "error": None,
                "output": output,
            }
        except ValidationGateError as exc:
            duration_ms = round((perf_counter() - started) * 1000, 1)
            entry = {
                "status": "failed",
                "cache_key": key,
                "duration_ms": duration_ms,
                "attempts": attempts,
                "cached": False,
                "error": str(exc),
                "output": exc.report,
            }
        except Exception as exc:
            duration_ms = round((perf_counter() - started) * 1000, 1)
            entry = {
                "status": "failed",
                "cache_key": key,
                "duration_ms": duration_ms,
                "attempts": attempts,
                "cached": False,
                "error": f"{type(exc).__name__}: {exc}",
                "output": None,
            }
        state["stages"][stage] = entry
        state["updated_at"] = _now()
        _save_state(job_id, state)
        observability.record_stage(
            stage, entry["duration_ms"], entry["status"], job_id=job_id, error=entry.get("error")
        )

    completed = all(
        (state["stages"].get(stage) or {}).get("status") == "completed"
        for stage in STAGE_ORDER
    )
    state["status"] = "completed" if completed else "failed"
    state["finished_at"] = _now()
    state["updated_at"] = state["finished_at"]
    _save_state(job_id, state)
    observability.record_pipeline_run(
        job_id,
        state["status"],
        (perf_counter() - run_started) * 1000,
        stages_completed=sum(
            1 for stage in STAGE_ORDER
            if (state["stages"].get(stage) or {}).get("status") == "completed"
        ),
        stages_cached=sum(
            1 for stage in STAGE_ORDER
            if (state["stages"].get(stage) or {}).get("cached")
        ),
        model_version=model,
    )
    return state


@celery_app.task(bind=True, name="app.core.pipeline.run_job_pipeline")
def run_pipeline_task(
    self,
    job_id: str,
    ruleset: str = metric_engine.DEFAULT_RULESET,
    model_version: str | None = None,
    force: bool = False,
):
    """Celery entry point for long/resumable pipeline jobs (queue: pipeline)."""
    return run_pipeline(job_id, ruleset=ruleset, model_version=model_version, force=force)