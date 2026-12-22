"""Multi-table upload helpers: archive expansion, table registry, FK inference."""

from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

import pandas as pd

SUPPORTED_EXTENSIONS = (".csv", ".xlsx", ".xls")

# Guard rails for archive expansion and relationship inference.
MAX_ARCHIVE_MEMBERS = 50
MAX_SAMPLE_VALUES = 2000
MAX_TARGET_VALUES = 200_000
MIN_KEY_OVERLAP = 0.5
# Raw data can hold duplicate dimension rows (the benchmark has duplicate
# customer/order ids); allow a small duplicate rate when detecting key columns.
MAX_KEY_DUPLICATE_RATIO = 0.05

_KEY_COLUMN_NAMES = {"id", "key", "code", "sku", "email"}
_KEY_SUFFIXES = ("_id", "_key", "_code", "_sku", "_email")


def logical_table_name(filename: str) -> str:
    """Turn a filename into a stable, JSON-friendly logical table name."""
    stem = PurePosixPath(filename.replace("\\", "/")).stem
    name = re.sub(r"[^a-z0-9]+", "_", stem.lower()).strip("_")
    if not name:
        return "table"
    return f"t_{name}" if name[0].isdigit() else name


def unique_table_names(filenames: list[str]) -> list[str]:
    """Derive unique logical names, suffixing collisions (orders, orders_2, ...)."""
    counts: dict[str, int] = {}
    used: set[str] = set()
    names: list[str] = []
    for filename in filenames:
        base = logical_table_name(filename)
        counts[base] = counts.get(base, 0) + 1
        candidate = base if counts[base] == 1 else f"{base}_{counts[base]}"
        while candidate in used:
            counts[base] += 1
            candidate = f"{base}_{counts[base]}"
        used.add(candidate)
        names.append(candidate)
    return names


def expand_uploads(files: list[tuple[str, bytes]], max_total_bytes: int) -> list[tuple[str, bytes]]:
    """Flatten uploaded files, expanding .zip archives and enforcing a total size cap."""
    expanded: list[tuple[str, bytes]] = []
    total = 0
    for filename, content in files:
        base = _basename(filename)
        lower = base.lower()
        if lower.endswith(".zip"):
            members = _read_zip(base, content, max_total_bytes)
        elif lower.endswith(SUPPORTED_EXTENSIONS):
            members = [(base, content)]
        else:
            raise ValueError(f"Unsupported file format: {base}")
        for member_name, member_bytes in members:
            total += len(member_bytes)
            if total > max_total_bytes:
                raise ValueError(
                    f"Total extracted size exceeds the {max_total_bytes // (1024 * 1024)} MB upload limit"
                )
            expanded.append((member_name, member_bytes))
    if not expanded:
        raise ValueError("No supported files found (CSV, XLSX, XLS or ZIP)")
    return expanded


def _basename(filename: str) -> str:
    return PurePosixPath(filename.replace("\\", "/")).name


def _read_zip(filename: str, content: bytes, max_bytes: int) -> list[tuple[str, bytes]]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        raise ValueError(f"Invalid ZIP archive: {filename}") from None

    members: list[tuple[str, bytes]] = []
    with archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            path = PurePosixPath(info.filename.replace("\\", "/"))
            if path.name.startswith(".") or "__MACOSX" in path.parts:
                continue
            if not path.name.lower().endswith(SUPPORTED_EXTENSIONS):
                continue
            if len(members) >= MAX_ARCHIVE_MEMBERS:
                raise ValueError(f"Too many files in archive {filename} (max {MAX_ARCHIVE_MEMBERS})")
            # Read with a hard cap instead of trusting the header size.
            with archive.open(info) as handle:
                data = handle.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError(f"File {path.name} in {filename} exceeds the upload limit")
            members.append((path.name, data))
    if not members:
        raise ValueError(f"No CSV/Excel files found in archive: {filename}")
    return members


def _singular(table_name: str) -> str:
    if table_name.endswith("ies") and len(table_name) > 3:
        return table_name[:-3] + "y"
    if table_name.endswith("s") and not table_name.endswith("ss"):
        return table_name[:-1]
    return table_name


def _is_key_name(column: str) -> bool:
    name = str(column).strip().lower()
    return name in _KEY_COLUMN_NAMES or name.endswith(_KEY_SUFFIXES)


def _norm_key(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _key_values(series: pd.Series) -> pd.Series:
    return series.dropna().map(_norm_key)


def _primary_key_candidates(tables: dict[str, pd.DataFrame]) -> dict[str, list[str]]:
    candidates: dict[str, list[str]] = {}
    for table_name, df in tables.items():
        row_count = len(df)
        if row_count == 0:
            continue
        for column in df.columns:
            if not _is_key_name(column):
                continue
            values = _key_values(df[column])
            non_null = len(values)
            if non_null == 0 or non_null / row_count < 0.95:
                continue
            if values.nunique() / non_null < (1 - MAX_KEY_DUPLICATE_RATIO):
                continue
            candidates.setdefault(table_name, []).append(str(column))
    return candidates


def _names_match(source_column: str, target_column: str, target_table: str) -> bool:
    src = str(source_column).strip().lower()
    dst = str(target_column).strip().lower()
    if src == dst:
        return True
    singular = _singular(target_table)
    if dst == "id" and src == f"{singular}_id":
        return True
    return src == f"{singular}_{dst}"


def _is_anchored(table_name: str, column: str) -> bool:
    """True when a column looks like the table's own key (id, order_id, ticket_id)."""
    name = str(column).strip().lower()
    last_singular = _singular(table_name.split("_")[-1])
    return name in {"id", f"{_singular(table_name)}_id", f"{last_singular}_id"}


def _direction_rank(candidate: dict[str, Any], tables: dict[str, pd.DataFrame]) -> tuple:
    """Prefer the edge with stronger containment, then the anchored-dimension direction."""
    forward_anchor = _is_anchored(candidate["to_table"], candidate["to_column"])
    reverse_anchor = _is_anchored(candidate["from_table"], candidate["from_column"])
    size_delta = len(tables[candidate["from_table"]]) - len(tables[candidate["to_table"]])
    return (
        candidate["_overlap"],
        int(forward_anchor) - int(reverse_anchor),
        size_delta,
    )


def infer_relationships(tables: dict[str, pd.DataFrame]) -> list[dict[str, Any]]:
    """Infer FK -> PK relationships from column names plus sampled value overlap."""
    pks = _primary_key_candidates(tables)
    target_cache: dict[tuple[str, str], set[str]] = {}

    def target_values(table: str, column: str) -> set[str]:
        key = (table, column)
        if key not in target_cache:
            values = _key_values(tables[table][column]).drop_duplicates().head(MAX_TARGET_VALUES)
            target_cache[key] = set(values)
        return target_cache[key]

    candidates: list[dict[str, Any]] = []
    for source_table, source_df in tables.items():
        for source_column in source_df.columns:
            source_column = str(source_column)
            # A column can be unique in its own table and still be a foreign
            # key (e.g. support_tickets.order_id); matching excludes self.
            if not _is_key_name(source_column):
                continue
            for target_table, target_pks in pks.items():
                if target_table == source_table:
                    continue
                target_column = next(
                    (pk for pk in target_pks if _names_match(source_column, pk, target_table)),
                    None,
                )
                if target_column is None:
                    continue
                sample = _key_values(source_df[source_column]).drop_duplicates().head(MAX_SAMPLE_VALUES)
                if len(sample) == 0:
                    continue
                targets = target_values(target_table, target_column)
                overlap = sum(1 for value in sample if value in targets) / len(sample)
                if overlap < MIN_KEY_OVERLAP:
                    continue
                candidates.append({
                    "from_table": source_table,
                    "from_column": source_column,
                    "to_table": target_table,
                    "to_column": target_column,
                    "_overlap": overlap,
                    "_sample_size": len(sample),
                    "confirmed": None,
                })

    # When both directions of the same column pair look plausible (tiny tables
    # where an FK happens to be unique), keep only the stronger direction.
    chosen: dict[tuple, dict[str, Any]] = {}
    for candidate in candidates:
        nodes = (
            (candidate["from_table"], candidate["from_column"]),
            (candidate["to_table"], candidate["to_column"]),
        )
        pair = tuple(sorted(nodes))
        current = chosen.get(pair)
        if current is None or _direction_rank(candidate, tables) > _direction_rank(current, tables):
            chosen[pair] = candidate

    relationships: list[dict[str, Any]] = []
    for candidate in chosen.values():
        overlap = candidate.pop("_overlap")
        sample_size = candidate.pop("_sample_size")
        candidate["confidence"] = round(0.5 + 0.5 * overlap, 2)
        candidate["reason"] = (
            f"Name match; {overlap:.0%} of {sample_size} sampled values "
            f"exist in {candidate['to_table']}.{candidate['to_column']}"
        )
        relationships.append(candidate)
    relationships.sort(
        key=lambda r: (-r["confidence"], r["from_table"], r["from_column"], r["to_table"])
    )
    return relationships


def build_job_data(loaded: list[tuple[str, bytes, pd.DataFrame]]) -> dict[str, Any]:
    """Build the job data payload: primary table at top level + table registry."""
    names = unique_table_names([filename for filename, _, _ in loaded])
    # The largest table is the most useful default for single-table EDA; ties keep upload order.
    primary_index = max(range(len(loaded)), key=lambda i: len(loaded[i][2]))
    uploaded_at = datetime.utcnow().isoformat()

    frames = {name: df for name, (_, _, df) in zip(names, loaded)}
    relationships = infer_relationships(frames)

    registry: dict[str, dict[str, Any]] = {}
    for index, (name, (filename, content, df)) in enumerate(zip(names, loaded)):
        entry: dict[str, Any] = {
            "filename": filename,
            "columns": [str(c) for c in df.columns],
            "rows": len(df),
            "file_size": len(content),
            "uploaded_at": uploaded_at,
            "primary": index == primary_index,
        }
        if index != primary_index:
            entry["data"] = df.to_dict(orient="list")
        registry[name] = entry

    primary_filename, primary_content, primary_df = loaded[primary_index]
    return {
        "filename": primary_filename,
        "data": primary_df.to_dict(orient="list"),
        "columns": [str(c) for c in primary_df.columns],
        "rows": len(primary_df),
        "file_size": len(primary_content),
        "uploaded_at": uploaded_at,
        "source": "file",
        "primary_table": names[primary_index],
        "tables": registry,
        "relationships": relationships,
    }


def build_schema(job_data: dict[str, Any]) -> dict[str, Any]:
    """Public view of the table registry + relationships for a job's data payload."""
    if not isinstance(job_data, dict):
        return {"tables": [], "relationships": []}

    registry = job_data.get("tables")
    relationships = job_data.get("relationships") or []
    if isinstance(registry, dict):
        tables = [
            {
                "name": name,
                "filename": meta.get("filename"),
                "rows": meta.get("rows", 0),
                "columns": meta.get("columns") or [],
                "primary": bool(meta.get("primary")),
                "file_size": meta.get("file_size"),
            }
            for name, meta in registry.items()
        ]
        return {"tables": tables, "relationships": relationships}

    # Legacy single-file job payload: synthesise a one-table registry.
    columns = job_data.get("columns")
    if columns is None and isinstance(job_data.get("data"), dict):
        columns = list(job_data["data"].keys())
    filename = job_data.get("filename")
    return {
        "tables": [{
            "name": logical_table_name(filename) if filename else "table",
            "filename": filename,
            "rows": job_data.get("rows", 0),
            "columns": columns or [],
            "primary": True,
            "file_size": job_data.get("file_size"),
        }],
        "relationships": relationships,
    }
