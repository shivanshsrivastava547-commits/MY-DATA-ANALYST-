"""
Exploratory Data Analysis agent.

Provides dataset profiling, visualizations, and summary statistics for
data analysis workflows.
"""

from celery import shared_task
import pandas as pd
import numpy as np
import json
from app.core.llm import (
    get_llm_client,
    get_llm_model,
    is_llm_configured,
    llm_error_metadata,
    llm_trace_extra,
)
from app.core.llm_reliability import CleaningPlan, ColumnDecisionMap
from app.core.tracing import add_trace_metadata, add_trace_tags, trace_stage, traced


def _parse_llm_json(text: str):
    """Parse a JSON reply from the LLM, tolerating markdown fences or extra prose."""
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw.strip("`")
        if raw.rstrip().endswith("```"):
            raw = raw.rstrip()[:-3].strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        starts = [i for i in (raw.find("{"), raw.find("[")) if i != -1]
        if not starts:
            raise
        start = min(starts)
        end = max(raw.rfind("}"), raw.rfind("]"))
        if end <= start:
            raise
        return json.loads(raw[start:end + 1])


@shared_task(bind=True)
def run_eda(self, analysis_id: str, approved_steps=None):
    return _run_eda(analysis_id, approved_steps=approved_steps)


@traced(name="eda.run_eda", run_type="chain")
def _run_eda(analysis_id: str, approved_steps=None):
    from app.core.job_manager_file import (
        get_analysis,
        get_job_data,
        update_analysis_status,
        save_analysis,
        save_job_data,
        _load_job,
        _save_job,
    )

  
    analysis = get_analysis(analysis_id)
    if not analysis or "job_id" not in analysis:
        raise ValueError(f"Invalid analysis_id={analysis_id}")

    # When resuming after an outlier-review pause, the dataset in the job file
    # is already cleaned. Keep the original preprocessing summary from that
    # earlier round so final EDA stats don't lose it.
    previous_preprocessing = None
    if approved_steps is not None:
        existing_eda = analysis.get("eda")
        if isinstance(existing_eda, dict):
            previous_preprocessing = existing_eda.get("preprocessing")

    job_id = analysis["job_id"]
    job = get_job_data(job_id)

    if not job or "data" not in job:
        raise ValueError(f"Job data not found for job_id={job_id}")

    add_trace_tags("eda")
    add_trace_metadata(
        analysis_id=analysis_id,
        job_id=job_id,
        approved_steps=len(approved_steps) if approved_steps else 0,
    )

    update_analysis_status(analysis_id, "running", progress=5, message="Loading and normalizing data...")

    with trace_stage("eda.load_and_normalize"):
        if isinstance(job["data"], dict):
            df = pd.DataFrame.from_dict(job["data"])
        else:
            df = pd.DataFrame(job["data"])

        if df.empty:
            raise ValueError("Failed to load dataframe")

        df = df.replace(r"^\s*$", np.nan, regex=True)
        for col in df.select_dtypes(include=["object", "string"]).columns:
            normalized = df[col].astype(str).str.strip().str.lower()
            missing_like = normalized.isin({"na", "n/a", "none", "null", "nan"})
            df.loc[missing_like, col] = np.nan
        # JSON round-trips turn datetime columns into strings (and NaT into
        # "NaT"); re-parse columns recorded by _save_progress on resume.
        restored_dates = []
        for col in job.get("datetime_columns") or []:
            if col in df.columns and not pd.api.types.is_datetime64_any_dtype(df[col]):
                df[col] = pd.to_datetime(df[col], format="mixed", errors="coerce")
                restored_dates.append(col)
        add_trace_metadata(
            rows=len(df),
            columns=len(df.columns),
            restored_datetime_columns=restored_dates or None,
        )
    add_trace_metadata(rows_in=len(df), columns_in=len(df.columns))

    def _save_progress():
        """Persist the in-progress dataframe so the next review round resumes from it."""
        save_job_data(job_id, {
            "filename": job.get("filename"),
            "data": df.to_dict(orient="list"),
            "datetime_columns": [c for c in df.columns if pd.api.types.is_datetime64_any_dtype(df[c])],
        })

    # Detect text columns that might be numeric
    has_typefix_steps = approved_steps is not None and any(
        s.get("action") in ("convert_numeric", "keep_as_text") for s in approved_steps
    )
    type_candidates = {}
    with trace_stage("eda.type_scan"):
        for col in df.select_dtypes(include=["object", "string"]).columns:
            vals = df[col].dropna()
            if len(vals) == 0:
                continue
            sample = vals.head(100)
            strip_chars = ""
            best_rate = 0
            for chars in ["", "$,", "%", "$, ", "$ "]:
                converted = 0
                for v in sample:
                    try:
                        cleaned = str(v).strip()
                        for c in chars:
                            cleaned = cleaned.replace(c, "")
                        float(cleaned)
                        converted += 1
                    except (ValueError, TypeError):
                        pass
                rate = converted / len(sample)
                if rate > best_rate:
                    best_rate = rate
                    strip_chars = chars
            if best_rate >= 0.5 and strip_chars:
                type_candidates[col] = {
                    "success_rate": round(best_rate * 100, 1),
                    "strip_chars": strip_chars,
                    "samples": [str(v) for v in sample.head(5).tolist()],
                    "total_non_null": len(vals),
                }
        add_trace_metadata(type_candidates=list(type_candidates))

    # Type fix proposal — if candidates found and not already approved
    if type_candidates and not has_typefix_steps and approved_steps is None and is_llm_configured():
        update_analysis_status(analysis_id, "running", progress=7, message="Checking for mistyped columns...")
        try:
            tf_lines = []
            for col, info in type_candidates.items():
                tf_lines.append(f"- {col}: samples {info['samples']}, {info['success_rate']}% convertible after stripping '{info['strip_chars']}'")

            tf_prompt = f"""You are a data scientist reviewing columns that are stored as text but might be numeric. For each column, decide if conversion is safe.

{chr(10).join(tf_lines)}

For each column return a JSON object with:
- "action": "convert_numeric" (safe to convert) or "keep_as_text" (unsafe, mixed content)
- "strip_chars": characters to remove before converting (e.g. "$,")
- "reason": one sentence why

Return ONLY a JSON object where keys are column names. No markdown."""

            client = get_llm_client()
            resp = client.messages.create(
                model=get_llm_model(),
                max_tokens=500,
                messages=[{"role": "user", "content": tf_prompt}],
                langsmith_extra=llm_trace_extra("type-fix decision", prompt_chars=len(tf_prompt)),
                response_schema=ColumnDecisionMap,
            )
            tf_decisions = _parse_llm_json(resp.content[0].text)

            tf_proposal = []
            for col, decision in tf_decisions.items():
                if col not in type_candidates:
                    continue
                info = type_candidates[col]
                action = decision.get("action", "keep_as_text")
                fail_count = int(info["total_non_null"] * (1 - info["success_rate"] / 100))
                tf_proposal.append({
                    "action": action,
                    "column": col,
                    "strip_chars": decision.get("strip_chars", info["strip_chars"]),
                    "reason": decision.get("reason", ""),
                    "success_rate": info["success_rate"],
                    "will_become_null": fail_count,
                    "total_values": info["total_non_null"],
                    "samples": info["samples"],
                    "category": "type_fix",
                })

            actionable = [s for s in tf_proposal if s["action"] == "convert_numeric"]
            if actionable:
                add_trace_metadata(stage="type_fix_review", proposed_columns=[s["column"] for s in actionable])
                job_data = _load_job(f"analysis_{analysis_id}") or {}
                job_data["cleaning_proposal"] = tf_proposal
                _save_job(f"analysis_{analysis_id}", job_data)
                update_analysis_status(analysis_id, "cleaning_review", progress=8, message="Review column type conversions before continuing...")
                return {"status": "cleaning_review", "proposal": tf_proposal}
        except Exception as e:
            add_trace_metadata(**llm_error_metadata("type-fix decision", e))
            print(f"Type fix detection failed: {e}")

    # Execute approved type fixes
    with trace_stage("eda.apply_type_fixes"):
        converted = []
        if has_typefix_steps and approved_steps is not None:
            for step in approved_steps:
                if step.get("action") == "convert_numeric" and step.get("column") in df.columns:
                    col = step["column"]
                    chars = step.get("strip_chars", "")
                    cleaned = df[col].astype(str).str.strip()
                    for c in chars:
                        cleaned = cleaned.str.replace(c, "", regex=False)
                    df[col] = pd.to_numeric(cleaned, errors="coerce")
                    converted.append(col)
            approved_steps = None
        add_trace_metadata(converted_columns=converted)

    # Detect date columns stored as text
    has_date_steps = approved_steps is not None and any(
        s.get("action") in ("convert_datetime", "keep_as_text") for s in approved_steps
    )
    date_candidates = {}
    with trace_stage("eda.date_scan"):
        for col in df.select_dtypes(include=["object", "string"]).columns:
            sample = df[col].dropna().head(20)
            if len(sample) == 0:
                continue
            try:
                parsed = pd.to_datetime(sample, format="mixed", dayfirst=False)
                success_rate = round(parsed.notna().mean() * 100, 1)
                if success_rate >= 60:
                    date_candidates[col] = {
                        "success_rate": success_rate,
                        "samples": [str(v) for v in sample.head(5).tolist()],
                        "total_non_null": int(df[col].notna().sum()),
                    }
            except Exception:
                pass
        add_trace_metadata(date_candidates=list(date_candidates))

    if date_candidates and not has_date_steps and approved_steps is None and is_llm_configured():
        update_analysis_status(analysis_id, "running", progress=8, message="Checking for date columns stored as text...")
        try:
            dt_lines = []
            for col, info in date_candidates.items():
                dt_lines.append(f"- {col}: samples {info['samples']}, {info['success_rate']}% parseable as dates")

            dt_prompt = f"""You are a data scientist reviewing columns that may contain dates stored as text. For each column, decide if conversion is safe.

{chr(10).join(dt_lines)}

For each column return a JSON object with:
- "action": "convert_datetime" (safe to convert) or "keep_as_text" (not actually dates)
- "dayfirst": true if dates appear to be day/month/year format, false if month/day/year or ISO
- "reason": one sentence why

Return ONLY a JSON object where keys are column names. No markdown."""

            client = get_llm_client()
            resp = client.messages.create(
                model=get_llm_model(),
                max_tokens=500,
                messages=[{"role": "user", "content": dt_prompt}],
                langsmith_extra=llm_trace_extra("date-format decision", prompt_chars=len(dt_prompt)),
                response_schema=ColumnDecisionMap,
            )
            dt_decisions = _parse_llm_json(resp.content[0].text)

            dt_proposal = []
            for col, decision in dt_decisions.items():
                if col not in date_candidates:
                    continue
                action = decision.get("action", "keep_as_text")
                info = date_candidates[col]
                fail_count = int(info["total_non_null"] * (1 - info["success_rate"] / 100))
                dt_proposal.append({
                    "action": action,
                    "column": col,
                    "dayfirst": decision.get("dayfirst", False),
                    "reason": decision.get("reason", ""),
                    "success_rate": info["success_rate"],
                    "will_become_null": fail_count,
                    "total_values": info["total_non_null"],
                    "samples": info["samples"],
                    "category": "date_fix",
                })

            actionable = [s for s in dt_proposal if s["action"] == "convert_datetime"]
            if actionable:
                add_trace_metadata(stage="date_fix_review", proposed_columns=[s["column"] for s in actionable])
                _save_progress()
                job_data = _load_job(f"analysis_{analysis_id}") or {}
                job_data["cleaning_proposal"] = dt_proposal
                _save_job(f"analysis_{analysis_id}", job_data)
                update_analysis_status(analysis_id, "cleaning_review", progress=8, message="Review date column conversions before continuing...")
                return {"status": "cleaning_review", "proposal": dt_proposal}
        except Exception as e:
            add_trace_metadata(**llm_error_metadata("date-format decision", e))
            print(f"Date detection failed: {e}")

    # Execute approved date conversions
    with trace_stage("eda.apply_date_fixes"):
        converted = []
        if has_date_steps and approved_steps is not None:
            for step in approved_steps:
                if step.get("action") == "convert_datetime" and step.get("column") in df.columns:
                    dayfirst = step.get("dayfirst", False)
                    df[step["column"]] = pd.to_datetime(df[step["column"]], format="mixed", dayfirst=dayfirst, errors="coerce")
                    converted.append(step["column"])
            approved_steps = None
        add_trace_metadata(converted_columns=converted)

    # Detect inconsistent categories
    has_merge_steps = approved_steps is not None and any(
        s.get("action") == "merge_categories" for s in approved_steps
    )
    cat_candidates = {}
    with trace_stage("eda.category_scan"):
        for col in df.select_dtypes(include=["object", "category"]).columns:
            nunique = df[col].nunique()
            if 2 <= nunique <= 100:
                cat_candidates[col] = [str(v) for v in df[col].dropna().unique().tolist()]
        add_trace_metadata(category_columns=list(cat_candidates))

    if cat_candidates and not has_merge_steps and approved_steps is None and is_llm_configured():
        update_analysis_status(analysis_id, "running", progress=8, message="Checking for inconsistent category names...")
        try:
            cat_lines = []
            for col, vals in cat_candidates.items():
                cat_lines.append(f"- {col}: {len(vals)} unique values: {vals}")

            cat_prompt = f"""You are a data scientist standardizing categorical columns. For each column, find values that mean the same thing but are written differently (casing, abbreviations, synonyms).

{chr(10).join(cat_lines)}

For each column that has inconsistencies, return a JSON object with:
- "mappings": dict where keys are the wrong/variant values and values are the correct standard form
- "reason": one sentence explaining what you found

Only include columns that actually have inconsistencies. If a column is clean, omit it.
Return ONLY a JSON object where keys are column names. Return empty object {{}} if nothing to merge. No markdown."""

            client = get_llm_client()
            resp = client.messages.create(
                model=get_llm_model(),
                max_tokens=800,
                messages=[{"role": "user", "content": cat_prompt}],
                langsmith_extra=llm_trace_extra("category merge decision", prompt_chars=len(cat_prompt)),
                response_schema=ColumnDecisionMap,
            )
            cat_decisions = _parse_llm_json(resp.content[0].text)

            cat_proposal = []
            for col, decision in cat_decisions.items():
                if col not in cat_candidates:
                    continue
                mappings = decision.get("mappings", {})
                if not mappings:
                    continue
                targets = {}
                for wrong, correct in mappings.items():
                    targets.setdefault(correct, []).append(wrong)
                cat_proposal.append({
                    "action": "merge_categories",
                    "column": col,
                    "mappings": mappings,
                    "merge_groups": targets,
                    "reason": decision.get("reason", ""),
                    "merge_count": len(mappings),
                    "category": "category_fix",
                })

            if cat_proposal:
                add_trace_metadata(stage="category_fix_review", proposed_columns=[s["column"] for s in cat_proposal])
                _save_progress()
                job_data = _load_job(f"analysis_{analysis_id}") or {}
                job_data["cleaning_proposal"] = cat_proposal
                _save_job(f"analysis_{analysis_id}", job_data)
                update_analysis_status(analysis_id, "cleaning_review", progress=9, message="Review category standardization before continuing...")
                return {"status": "cleaning_review", "proposal": cat_proposal}
        except Exception as e:
            add_trace_metadata(**llm_error_metadata("category merge decision", e))
            print(f"Category fix detection failed: {e}")

    # Execute approved category merges
    with trace_stage("eda.apply_category_merges"):
        merged = []
        if has_merge_steps and approved_steps is not None:
            for step in approved_steps:
                if step.get("action") == "merge_categories" and step.get("column") in df.columns:
                    df[step["column"]] = df[step["column"]].replace(step.get("mappings", {}))
                    merged.append(step["column"])
            approved_steps = None
        add_trace_metadata(merged_columns=merged)

    with trace_stage("eda.cleaning_plan_build"):
        original_rows = len(df)
        original_duplicates = int(df.duplicated().sum())
        original_missing = int(df.isnull().sum().sum())

        # Reference stats from raw data — used for fill values before any cleaning changes the data
        ref_stats = {}
        for col in df.columns:
            cs = {}
            if pd.api.types.is_numeric_dtype(df[col]) and df[col].notna().any():
                cs["median"] = float(df[col].median())
                cs["mean"] = float(df[col].mean())
            if df[col].mode().size > 0:
                cs["mode"] = df[col].mode().iloc[0]
            ref_stats[col] = cs

        # Build compact column summary for the cleaning-plan prompt
        col_lines = []
        for col in df.columns:
            miss_pct = df[col].isnull().mean() * 100
            samples = [str(v) for v in df[col].dropna().head(3).tolist()]
            line = f"- {col} ({df[col].dtype}): {miss_pct:.1f}% missing, {df[col].nunique()} unique, samples: {samples}"
            if "median" in ref_stats[col]:
                line += f", median={ref_stats[col]['median']:.2f}"
            col_lines.append(line)
        add_trace_metadata(
            rows=original_rows,
            columns=len(df.columns),
            prompt_columns=len(col_lines),
            duplicates_found=original_duplicates,
            missing_cells=original_missing,
        )

    # Ask Claude for per-column cleaning decisions (skip if user already approved steps)
    cleaning_steps = []
    cleaning_from_user = approved_steps is not None
    if cleaning_from_user:
        cleaning_steps = approved_steps
        update_analysis_status(analysis_id, "running", progress=10, message="Applying your approved cleaning steps...")
    elif is_llm_configured():
        try:
            cleaning_prompt = f"""You are a data scientist cleaning a dataset. Return a JSON array of cleaning steps in execution order.

Dataset: {len(df)} rows, {len(df.columns)} columns, {original_duplicates} duplicate rows

Columns:
{chr(10).join(col_lines)}

Available actions (use ONLY these exact action names):
- {{"action": "fill_median", "column": "name", "reason": "..."}} — numeric columns only
- {{"action": "fill_mean", "column": "name", "reason": "..."}} — numeric columns only
- {{"action": "fill_mode", "column": "name", "reason": "..."}} — any column type
- {{"action": "fill_value", "column": "name", "value": 0, "reason": "..."}} — fill with a specific value
- {{"action": "drop_column", "column": "name", "reason": "..."}} — remove entire column
- {{"action": "drop_rows_missing", "column": "name", "reason": "..."}} — remove rows where this column is null
- {{"action": "drop_duplicates", "reason": "..."}} — remove duplicate rows

Rules:
- Only act on columns that have missing values or clear issues
- >70% missing → consider dropping the column
- Low missing on categorical → fill_mode
- Low missing on numeric → fill_median if skewed, fill_mean if symmetric
- Include drop_duplicates only if duplicates exist and data shouldn't have them
- Every step must have a "reason"
- If a column has 0% missing, do NOT include it

Return ONLY the JSON array. No markdown fences, no explanation."""

            add_trace_metadata(cleaning_prompt_chars=len(cleaning_prompt))
            client = get_llm_client()
            resp = client.messages.create(
                model=get_llm_model(),
                max_tokens=1000,
                messages=[{"role": "user", "content": cleaning_prompt}],
                langsmith_extra=llm_trace_extra("cleaning plan", prompt_chars=len(cleaning_prompt)),
                response_schema=CleaningPlan,
            )
            parsed = _parse_llm_json(resp.content[0].text)
            if isinstance(parsed, list):
                cleaning_steps = parsed
        except Exception as e:
            add_trace_metadata(**llm_error_metadata("cleaning plan", e))
            print(f"Intelligent cleaning failed: {e}")

    add_trace_metadata(cleaning_steps_proposed=len(cleaning_steps))

    # Phase 1: If Claude proposed steps and user hasn't approved yet, save proposal and pause
    if cleaning_steps and approved_steps is None:
        proposal = []
        for step in cleaning_steps:
            col = step.get("column")
            enriched = {**step}
            if col and col in df.columns:
                enriched["missing_count"] = int(df[col].isnull().sum())
                enriched["missing_pct"] = round(df[col].isnull().mean() * 100, 1)
                enriched["total_rows"] = len(df)
            elif step.get("action") == "drop_duplicates":
                enriched["duplicate_count"] = original_duplicates
            proposal.append(enriched)

        add_trace_metadata(stage="cleaning_review", proposed_actions=[s.get("action") for s in cleaning_steps])
        _save_progress()
        job_data = _load_job(f"analysis_{analysis_id}") or {}
        job_data["cleaning_proposal"] = proposal
        _save_job(f"analysis_{analysis_id}", job_data)
        update_analysis_status(analysis_id, "cleaning_review", progress=15, message="Waiting for your approval on cleaning decisions...")
        return {"status": "cleaning_review", "proposal": proposal}

    # Phase 2: Execute cleaning with approved steps
    with trace_stage("eda.apply_cleaning"):
        executed_steps = []
        duplicates_removed = 0
        rows_removed_missing = 0

        if cleaning_steps:
            for step in cleaning_steps:
                a = step.get("action")
                col = step.get("column")
                try:
                    if a in ("fill_median", "fill_mean") and col in df.columns and pd.api.types.is_numeric_dtype(df[col]):
                        key = "median" if a == "fill_median" else "mean"
                        val = ref_stats.get(col, {}).get(key, 0)
                        n = int(df[col].isnull().sum())
                        df[col] = df[col].fillna(val)
                        step["affected"] = f"{n} values filled with {val:.2f}"
                    elif a == "fill_mode" and col in df.columns:
                        val = ref_stats.get(col, {}).get("mode")
                        if val is not None:
                            n = int(df[col].isnull().sum())
                            df[col] = df[col].fillna(val)
                            step["affected"] = f"{n} values filled with '{val}'"
                    elif a == "fill_value" and col in df.columns:
                        val = step.get("value", 0)
                        n = int(df[col].isnull().sum())
                        df[col] = df[col].fillna(val)
                        step["affected"] = f"{n} values filled with {val}"
                    elif a == "drop_column" and col in df.columns:
                        df = df.drop(columns=[col])
                        step["affected"] = "column removed"
                    elif a == "drop_rows_missing" and col in df.columns:
                        n = int(df[col].isnull().sum())
                        df = df.dropna(subset=[col])
                        rows_removed_missing += n
                        step["affected"] = f"{n} rows removed"
                    elif a == "drop_duplicates":
                        n = int(df.duplicated().sum())
                        df = df.drop_duplicates()
                        duplicates_removed = n
                        step["affected"] = f"{n} rows removed"
                    elif a == "cap_outliers" and col in df.columns and pd.api.types.is_numeric_dtype(df[col]):
                        lb, ub = step.get("lower_bound"), step.get("upper_bound")
                        if lb is not None and ub is not None:
                            n_low = int((df[col] < lb).sum())
                            n_high = int((df[col] > ub).sum())
                            df[col] = df[col].clip(lower=lb, upper=ub)
                            step["affected"] = f"{n_low + n_high} values capped to [{lb}, {ub}]"
                    elif a == "remove_outliers" and col in df.columns and pd.api.types.is_numeric_dtype(df[col]):
                        lb, ub = step.get("lower_bound"), step.get("upper_bound")
                        if lb is not None and ub is not None:
                            mask = (df[col] >= lb) & (df[col] <= ub)
                            n = int((~mask).sum())
                            df = df[mask]
                            step["affected"] = f"{n} rows removed"
                    executed_steps.append(step)
                except Exception:
                    pass
        elif not cleaning_from_user:
            # Safe fallback when no cleaning plan is available (LLM not
            # configured or still failing after retries): remove exact
            # duplicates but keep rows with missing values instead of
            # dropping most of the dataset.
            duplicates_removed = int(df.duplicated().sum())
            df = df.drop_duplicates()
            rows_kept_missing = int(df.isnull().any(axis=1).sum())
            executed_steps = [
                {"action": "drop_duplicates", "reason": "fallback — no cleaning plan available", "affected": f"{duplicates_removed} rows removed"},
                {"action": "keep_missing_rows", "reason": "fallback — rows with missing values kept", "affected": f"{rows_kept_missing} rows with missing values kept"},
            ]

        if isinstance(previous_preprocessing, dict) and previous_preprocessing:
            prior_steps = list(previous_preprocessing.get("cleaning_steps") or [])
            prior_keys = {(s.get("action"), s.get("column")) for s in prior_steps}
            merged_steps = prior_steps + [
                s for s in executed_steps
                if (s.get("action"), s.get("column")) not in prior_keys
            ]
            total_original_rows = int(previous_preprocessing.get("original_rows", original_rows) or 0)
            total_rows_missing_removed = int(previous_preprocessing.get("rows_with_missing_removed", 0) or 0) + rows_removed_missing
            preprocessing_info = {
                "original_rows": total_original_rows,
                "original_total_missing_cells": previous_preprocessing.get("original_total_missing_cells", original_missing),
                "duplicates_found": previous_preprocessing.get("duplicates_found", original_duplicates),
                "duplicates_removed": previous_preprocessing.get("duplicates_removed", duplicates_removed),
                "rows_with_missing_removed": total_rows_missing_removed,
                "cleaned_rows": len(df),
                "data_quality_score": round(100 * (len(df) / total_original_rows), 2) if total_original_rows > 0 else 0,
                "cleaning_steps": merged_steps,
            }
        else:
            preprocessing_info = {
                "original_rows": original_rows,
                "original_total_missing_cells": original_missing,
                "duplicates_found": original_duplicates,
                "duplicates_removed": duplicates_removed,
                "rows_with_missing_removed": rows_removed_missing,
                "cleaned_rows": len(df),
                "data_quality_score": round(100 * (len(df) / original_rows), 2) if original_rows > 0 else 0,
                "cleaning_steps": executed_steps,
            }

        action_counts = {}
        for s in executed_steps:
            act = s.get("action") or "unknown"
            action_counts[act] = action_counts.get(act, 0) + 1
        add_trace_metadata(
            rows_before=original_rows,
            rows_after=len(df),
            actions=action_counts,
            duplicates_removed=duplicates_removed,
            rows_removed_missing=rows_removed_missing,
            outlier_actions=action_counts.get("cap_outliers", 0) + action_counts.get("remove_outliers", 0),
        )

    if df.empty:
        raise ValueError("No data remaining after cleaning")


    def safe_float(value, default=0.0):
        """Convert to float, replacing NaN/Inf with default"""
        try:
            val = float(value)
            if np.isnan(val) or np.isinf(val):
                return default
            return round(val, 4)
        except (ValueError, TypeError):
            return default

    with trace_stage("eda.compute_stats"):
        eda = {}
        eda["row_count"] = len(df)
        eda["column_count"] = len(df.columns)
        eda["columns"] = list(df.columns)
        eda["dtypes"] = {col: str(dtype) for col, dtype in df.dtypes.items()}
        eda["unique_counts"] = {col: int(df[col].nunique()) for col in df.columns}
        eda["sample_values"] = {col: [str(v) for v in df[col].dropna().head(3).tolist()] for col in df.columns}
        eda["preprocessing"] = preprocessing_info

        update_analysis_status(analysis_id, "running", progress=30, message="Computing column statistics...")

        eda["missing_values"] = {
            col: int(df[col].isnull().sum()) for col in df.columns
        }
        eda["missing_percentage"] = {
            col: round(100 * df[col].isnull().sum() / len(df), 2) for col in df.columns
        }

        update_analysis_status(analysis_id, "running", progress=50, message="Analyzing numeric distributions...")

        numeric_cols = df.select_dtypes(include="number").columns.tolist()
        eda["numeric_columns"] = numeric_cols
        eda["numeric_stats"] = {}

        for col in numeric_cols:
            if df[col].notna().sum() == 0:
                eda["numeric_stats"][col] = {
                    "mean": 0.0,
                    "median": 0.0,
                    "std": 0.0,
                    "min": 0.0,
                    "max": 0.0,
                    "q25": 0.0,
                    "q75": 0.0,
                    "skewness": 0.0,
                    "kurtosis": 0.0,
                }
            else:
                eda["numeric_stats"][col] = {
                    "mean": safe_float(df[col].mean()),
                    "median": safe_float(df[col].median()),
                    "std": safe_float(df[col].std()),
                    "min": safe_float(df[col].min()),
                    "max": safe_float(df[col].max()),
                    "q25": safe_float(df[col].quantile(0.25)),
                    "q75": safe_float(df[col].quantile(0.75)),
                    "skewness": safe_float(df[col].skew()),
                    "kurtosis": safe_float(df[col].kurtosis()),
                }
        add_trace_metadata(rows=len(df), columns=len(df.columns), numeric_columns=len(numeric_cols))

    update_analysis_status(analysis_id, "running", progress=60, message="Detecting outliers...")
    # Outlier detection — reuses q25/q75 already computed above
    outlier_info = {}
    with trace_stage("eda.outlier_scan"):
        for col in numeric_cols:
            stats = eda["numeric_stats"][col]
            q25, q75 = stats["q25"], stats["q75"]
            iqr = q75 - q25
            if iqr == 0:
                continue
            lower = q25 - 1.5 * iqr
            upper = q75 + 1.5 * iqr
            low_out = df[df[col] < lower][col]
            high_out = df[df[col] > upper][col]
            if len(low_out) == 0 and len(high_out) == 0:
                continue
            outlier_info[col] = {
                "lower_bound": round(lower, 2),
                "upper_bound": round(upper, 2),
                "low_count": len(low_out),
                "high_count": len(high_out),
                "low_examples": sorted([safe_float(v) for v in low_out.head(3).tolist()]),
                "high_examples": sorted([safe_float(v) for v in high_out.head(3).tolist()], reverse=True),
                "total": len(low_out) + len(high_out),
                "percentage": round((len(low_out) + len(high_out)) / len(df) * 100, 2),
            }
        add_trace_metadata(
            outlier_columns=list(outlier_info),
            outliers_total=sum(info["total"] for info in outlier_info.values()),
        )

    # Claude assesses outliers — only if any exist
    if outlier_info and is_llm_configured():
        try:
            o_lines = []
            for col, info in outlier_info.items():
                line = f"- {col}: normal range {info['lower_bound']}–{info['upper_bound']}, {info['total']} outliers ({info['percentage']}%)"
                if info["low_count"] > 0:
                    line += f"\n  Low: {info['low_examples']} ({info['low_count']} below {info['lower_bound']})"
                if info["high_count"] > 0:
                    line += f"\n  High: {info['high_examples']} ({info['high_count']} above {info['upper_bound']})"
                o_lines.append(line)

            outlier_prompt = f"""You are a data analyst reviewing outliers detected via IQR method. For each column, assess the outliers and recommend an action.

{chr(10).join(o_lines)}

For each column return a JSON object with:
- "assessment": one sentence — are these data errors, legitimate extreme values, or placeholders?
- "action": one of "keep" (legitimate values, don't touch), "cap" (clip to bounds — for data errors at extremes), "remove" (drop rows — for clearly invalid entries)
- "reason": why you chose this action

Return ONLY a JSON object where keys are column names. No markdown."""

            add_trace_metadata(outlier_prompt_chars=len(outlier_prompt))
            client = get_llm_client()
            resp = client.messages.create(
                model=get_llm_model(),
                max_tokens=500,
                messages=[{"role": "user", "content": outlier_prompt}],
                langsmith_extra=llm_trace_extra("outlier assessment", prompt_chars=len(outlier_prompt)),
                response_schema=ColumnDecisionMap,
            )
            assessments = _parse_llm_json(resp.content[0].text)
            for col in outlier_info:
                if col in assessments:
                    val = assessments[col]
                    if isinstance(val, dict):
                        outlier_info[col]["assessment"] = val.get("assessment", "")
                        outlier_info[col]["recommended_action"] = val.get("action", "keep")
                        outlier_info[col]["action_reason"] = val.get("reason", "")
                    else:
                        outlier_info[col]["assessment"] = str(val)
        except Exception as e:
            add_trace_metadata(**llm_error_metadata("outlier assessment", e))
            print(f"Outlier assessment failed: {e}")

    eda["outlier_analysis"] = outlier_info

    # Outlier proposal — pause if Claude recommends cap/remove and this isn't already an outlier re-entry
    has_outlier_steps = approved_steps is not None and any(
        s.get("action") in ("cap_outliers", "remove_outliers", "keep_outliers") for s in approved_steps
    )
    if not has_outlier_steps and outlier_info:
        outlier_proposal = []
        for col, info in outlier_info.items():
            action = info.get("recommended_action", "keep")
            if action in ("cap", "remove"):
                outlier_proposal.append({
                    "action": f"{action}_outliers",
                    "column": col,
                    "reason": info.get("action_reason", info.get("assessment", "")),
                    "assessment": info.get("assessment", ""),
                    "outlier_count": info["total"],
                    "outlier_pct": info["percentage"],
                    "lower_bound": info["lower_bound"],
                    "upper_bound": info["upper_bound"],
                    "category": "outlier",
                })
        if outlier_proposal:
            add_trace_metadata(stage="outlier_review", proposed_columns=[s["column"] for s in outlier_proposal])
            _save_progress()
            save_analysis(analysis_id, eda)
            job_data = _load_job(f"analysis_{analysis_id}") or {}
            job_data["cleaning_proposal"] = outlier_proposal
            _save_job(f"analysis_{analysis_id}", job_data)
            update_analysis_status(analysis_id, "cleaning_review", progress=65, message="Review outlier treatment before continuing...")
            return {"status": "cleaning_review", "proposal": outlier_proposal}

    update_analysis_status(analysis_id, "running", progress=70, message="Analyzing categories and correlations...")

    with trace_stage("eda.compute_relationships"):
        categorical_cols = df.select_dtypes(include=["object", "category"]).columns.tolist()
        eda["categorical_columns"] = categorical_cols
        eda["categorical_stats"] = {}

        for col in categorical_cols:
            value_counts = df[col].value_counts()
            eda["categorical_stats"][col] = {
                "unique_count": int(df[col].nunique()),
                "top_value": str(value_counts.index[0]) if len(value_counts) > 0 else None,
                "top_value_count": int(value_counts.iloc[0]) if len(value_counts) > 0 else 0,
                "mode": str(df[col].mode()[0]) if len(df[col].mode()) > 0 else None,
            }

        if len(numeric_cols) > 1:
            corr_matrix = df[numeric_cols].corr()

            corr_matrix = corr_matrix.fillna(0.0).replace([np.inf, -np.inf], 0.0)
            eda["correlation"] = {
                col: {k: safe_float(v) for k, v in row.items()}
                for col, row in corr_matrix.to_dict().items()
            }

        eda["data_quality"] = {
            "completeness": round(100 * (1 - (sum(eda["missing_values"].values()) / (len(df) * len(df.columns)))), 2) if len(df) > 0 else 100,
            "uniqueness": round(100 * (1 - (duplicates_removed / original_rows)), 2) if original_rows > 0 else 100,
            "consistency_score": preprocessing_info["data_quality_score"]
        }
        add_trace_metadata(
            categorical_columns=len(categorical_cols),
            numeric_columns=len(numeric_cols),
            has_correlation="correlation" in eda,
        )

    update_analysis_status(analysis_id, "running", progress=85, message="Saving cleaned data and results...")

    with trace_stage("eda.save_results"):
        cleaned_job_payload = {
            "filename": job.get("filename"),
            "data": df.to_dict(orient="list"),
        }
        save_job_data(job_id, cleaned_job_payload)

        save_analysis(analysis_id, eda)

        update_analysis_status(analysis_id, "completed", progress=100, message="Analysis complete")
        add_trace_metadata(cleaned_rows=len(df), columns=len(df.columns))

    add_trace_metadata(
        stage="completed",
        rows_after_cleaning=len(df),
        columns_after_cleaning=len(df.columns),
        cleaning_steps_executed=len(executed_steps),
    )

    return {"analysis_id": analysis_id, "eda": eda, "preprocessing": preprocessing_info}
