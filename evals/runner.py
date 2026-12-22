"""Headless eval runner: run benchmark pipeline, score, store and compare runs.

Usage from the repository root:
    backend/.venv/Scripts/python.exe -m evals --tag baseline
    backend/.venv/Scripts/python.exe -m evals --model gemini:gemini-3.5-flash-lite --prompt-version v2
    backend/.venv/Scripts/python.exe -m evals --compare <run_id or result.json>
    backend/.venv/Scripts/python.exe -m evals --structured agent_output.json --model my-model
    backend/.venv/Scripts/python.exe -m evals --langsmith
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .compare import compare_runs
from .grader import grade_structured
from .pipeline import DEFAULT_RULESET, ROOT, run_benchmark_pipeline
from .tasks import derive_tasks, load_expectations

DEFAULT_DATA_DIR = ROOT / "benchmark_harbor_hearth" / "data"
DEFAULT_GROUND_TRUTH = ROOT / "benchmark_harbor_hearth" / "ground_truth.json"
DEFAULT_EXPECTED_MD = ROOT / "benchmark_harbor_hearth" / "EXPECTED_ANALYSIS.md"
DEFAULT_OUT_DIR = ROOT / "evals" / "results"


def _git_version(root: Path = ROOT) -> str:
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=root,
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        dirty = subprocess.check_output(
            ["git", "status", "--porcelain"],
            cwd=root,
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        return f"{commit}+dirty" if dirty else commit
    except Exception:
        return "unknown"


def _default_model() -> str:
    try:
        from app.core.config import settings
        provider = (getattr(settings, "LLM_PROVIDER", "") or "anthropic").lower()
        if provider in ("gemini", "google"):
            model = settings.GEMINI_MODEL
        else:
            model = settings.ANTHROPIC_MODEL
        return f"{provider}:{model}"
    except Exception:
        return "deterministic"


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]+", "-", value or "run").strip("-").lower()
    return cleaned[:40] or "run"


def _make_run_id(out_dir: Path | None, now: datetime, tag: str) -> str:
    base = f"{now.strftime('%Y%m%dT%H%M%SZ')}-{_slug(tag)}"
    existing = (
        {path.stem for path in out_dir.glob("*.json")}
        if out_dir is not None and out_dir.is_dir()
        else set()
    )
    run_id = base
    suffix = 2
    while run_id in existing:
        run_id = f"{base}-{suffix}"
        suffix += 1
    return run_id


def _load_baseline(
    out_dir: Path | None,
    baseline: str | None,
    exclude_run_id: str,
) -> dict[str, Any] | None:
    if baseline:
        candidate_path = Path(baseline)
        if not candidate_path.is_file() and out_dir is not None:
            candidate_path = out_dir / f"{baseline}.json"
        if not candidate_path.is_file():
            raise FileNotFoundError(f"Baseline run not found: {baseline}")
        return json.loads(candidate_path.read_text(encoding="utf-8"))

    if out_dir is None or not out_dir.is_dir():
        return None
    for path in sorted(out_dir.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
        if path.stem == exclude_run_id:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, dict) and "summary" in data and "results" in data:
            return data
    return None


def run_eval(
    *,
    data_dir: str | Path = DEFAULT_DATA_DIR,
    ground_truth_path: str | Path = DEFAULT_GROUND_TRUTH,
    expected_md_path: str | Path = DEFAULT_EXPECTED_MD,
    ruleset: str = DEFAULT_RULESET,
    out_dir: str | Path = DEFAULT_OUT_DIR,
    tag: str = "benchmark",
    model: str | None = None,
    prompt_version: str | None = None,
    code_version: str | None = None,
    baseline: str | None = None,
    compare_latest: bool = True,
    save: bool = True,
    langsmith: bool = False,
    langsmith_dataset: str = "harbor_hearth_evals_v1",
    experiment_prefix: str | None = None,
    tasks: list[dict[str, Any]] | None = None,
    structured_output: str | Path | dict[str, Any] | None = None,
    report_dir: str | Path | None = None,
    pipeline_fn=run_benchmark_pipeline,
    langsmith_client: Any = None,
    evaluate_fn: Any = None,
) -> dict[str, Any]:
    """Execute the benchmark pipeline (or grade existing JSON), store and compare."""
    ground_truth_path = Path(ground_truth_path)
    expected_md_path = Path(expected_md_path)
    out_dir = Path(out_dir)

    if tasks is None:
        tasks = derive_tasks(ground_truth_path, expected_md_path)
    if structured_output is not None:
        if isinstance(structured_output, dict):
            structured = structured_output
        else:
            structured = json.loads(Path(structured_output).read_text(encoding="utf-8"))
        timings: dict[str, float] = {}
    else:
        structured, timings = pipeline_fn(Path(data_dir), ruleset)
    graded = grade_structured(structured, tasks)

    now = datetime.now(timezone.utc)
    run_id = _make_run_id(out_dir if save else None, now, tag)
    meta = structured.get("meta") or {}
    dataset = structured.get("dataset") or {}
    versions = {
        "prompt_version": prompt_version or "deterministic-v1",
        "model": model or _default_model(),
        "code_version": code_version or _git_version(),
        "ruleset": meta.get("version"),
        "rules_hash": meta.get("rules_hash"),
        "dq_version": meta.get("dq_version"),
        "dataset_hash": dataset.get("hash"),
    }
    result: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "tag": tag,
        "created_at": now.isoformat(),
        "versions": versions,
        "expectations": load_expectations(expected_md_path),
        "timings_ms": timings,
        "summary": graded["summary"],
        "results": graded["results"],
        "output": structured,
    }

    if report_dir is not None:
        from app.core.report_builder import build_report, export_report

        report_dir = Path(report_dir) if isinstance(report_dir, str) else report_dir
        report = build_report(structured)
        report_artifacts = export_report(report, report_dir, stem=run_id)
        result["report"] = {
            "artifacts": report_artifacts,
            "sections": [section.get("id") for section in report.get("sections") or []],
        }

    if baseline is not None or (compare_latest and save):
        base = _load_baseline(out_dir if save else None, baseline, exclude_run_id=run_id)
        if base is not None:
            result["comparison"] = compare_runs(base, result)

    if langsmith:
        try:
            from .langsmith_sync import run_langsmith
            result["langsmith"] = run_langsmith(
                structured,
                tasks,
                dataset_name=langsmith_dataset,
                experiment_prefix=experiment_prefix or f"{_slug(tag)}-{run_id}",
                metadata={"run_id": run_id, **versions},
                client=langsmith_client,
                evaluate_fn=evaluate_fn,
            )
        except Exception as exc:  # local result must still be stored
            result["langsmith"] = {
                "status": "error",
                "error": f"{type(exc).__name__}: {exc}",
            }

    if save:
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / f"{run_id}.json"
        target.write_text(
            json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        result["result_path"] = str(target)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m evals",
        description="Run, score, store and compare Harbor & Hearth benchmark evals.",
    )
    parser.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    parser.add_argument("--ground-truth", default=str(DEFAULT_GROUND_TRUTH))
    parser.add_argument("--expected-md", default=str(DEFAULT_EXPECTED_MD))
    parser.add_argument("--ruleset", default=DEFAULT_RULESET)
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--tag", default="benchmark")
    parser.add_argument("--model", default=None, help="Model/version label stored with the run")
    parser.add_argument("--prompt-version", default=None, help="Prompt version label stored with the run")
    parser.add_argument("--code-version", default=None, help="Code version label (default: git HEAD)")
    parser.add_argument("--structured", default=None,
                        help="Grade an existing structured-output JSON instead of running the pipeline")
    parser.add_argument("--report-dir", default=None,
                        help="Also write the analyst report (.md/.pdf/.json + SVG charts) to this directory")
    parser.add_argument("--min-score", type=float, default=None,
                        help="Exit non-zero when the overall score is below this threshold (for nightly CI)")
    parser.add_argument("--compare", default=None, help="Baseline run id or result JSON path")
    parser.add_argument("--no-compare", action="store_true", help="Do not auto-compare with the latest run")
    parser.add_argument("--no-save", action="store_true", help="Do not write the result JSON")
    parser.add_argument("--langsmith", action="store_true", help="Sync dataset and run a LangSmith experiment")
    parser.add_argument("--langsmith-dataset", default="harbor_hearth_evals_v1")
    parser.add_argument("--experiment-prefix", default=None)
    parser.add_argument("--json", action="store_true", help="Print the full result JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = run_eval(
        data_dir=args.data_dir,
        ground_truth_path=args.ground_truth,
        expected_md_path=args.expected_md,
        ruleset=args.ruleset,
        out_dir=args.out_dir,
        tag=args.tag,
        model=args.model,
        prompt_version=args.prompt_version,
        code_version=args.code_version,
        structured_output=args.structured,
        report_dir=args.report_dir,
        baseline=args.compare,
        compare_latest=not args.no_compare,
        save=not args.no_save,
        langsmith=args.langsmith,
        langsmith_dataset=args.langsmith_dataset,
        experiment_prefix=args.experiment_prefix,
    )
    overall = result["summary"]["overall"]
    threshold_failed = args.min_score is not None and overall["score"] < args.min_score
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
        if threshold_failed:
            print(
                f"threshold failed: score {overall['score']:.4f} < {args.min_score:.4f}",
                file=sys.stderr,
            )
            return 1
        return 0

    print(f"run_id: {result['run_id']}")
    print(f"score: {overall['score']:.4f} ({overall['passed']}/{overall['total']} passed)")
    for section, stats in result["summary"]["by_section"].items():
        print(f"  {section}: {stats['passed']}/{stats['total']} ({stats['score']:.3f})")
    for kind, stats in result["summary"]["by_kind"].items():
        print(f"  [{kind}] {stats['passed']}/{stats['total']} ({stats['score']:.3f})")
    comparison = result.get("comparison")
    if comparison:
        print(
            f"comparison vs {comparison['baseline']['run_id']}: "
            f"delta {comparison['overall']['delta']:+.4f}, "
            f"regressions {len(comparison['regressed'])}, "
            f"improvements {len(comparison['improved'])}"
        )
    if result.get("langsmith"):
        print(f"langsmith: {result['langsmith'].get('status')}")
    if result.get("result_path"):
        print(f"stored: {result['result_path']}")
    if threshold_failed:
        print(f"threshold failed: score {overall['score']:.4f} < {args.min_score:.4f}")
        return 1
    return 0
