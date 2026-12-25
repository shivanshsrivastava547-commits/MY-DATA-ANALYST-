"""Isolated one-shot subprocess runner for model-generated pandas code.

The parent pickles the read-only table snapshot plus code to a fresh child
interpreter started with ``-I``. The child applies an OS memory limit before
importing pandas, installs an audit hook that blocks network / process /
filesystem access and non-allowlisted imports, then executes the code and
returns one JSON result. Parent enforces the wall-clock timeout and kills the
child on expiry.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import pickle
import secrets
import subprocess
import sys
import time

_SAFE_STDLIB = frozenset({
    "abc", "array", "bisect", "calendar", "collections", "copy", "csv",
    "dataclasses", "datetime", "decimal", "enum", "fractions", "functools",
    "heapq", "io", "itertools", "json", "math", "numbers", "operator",
    "random", "re", "statistics", "string", "textwrap", "typing",
    "unicodedata", "warnings", "zoneinfo",
})
_ALLOWED_ROOTS = _SAFE_STDLIB | frozenset({
    "pandas", "numpy", "dateutil", "pytz", "tzdata", "numexpr", "bottleneck",
})
_NETWORK_PREFIXES = (
    "socket.", "ssl.", "urllib.", "http.client.", "ftplib.", "smtplib.",
    "imaplib.", "poplib.", "nntplib.", "webbrowser.", "asyncio.",
)
_BLOCKED_EVENTS = frozenset({
    "subprocess.Popen", "os.system", "os.spawn", "os.exec", "os.execv",
    "os.posix_spawn", "os.fork", "os.forkpty", "pty.spawn", "os.startfile",
    "os.kill", "os.putenv", "os.unsetenv", "winreg.OpenKey",
    "winreg.CreateKey", "sys.addaudithook",
})
_FS_MUTATION_EVENTS = frozenset({
    "os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.chmod",
    "os.chown", "os.truncate", "os.link", "os.symlink", "os.makedirs",
    "shutil.copyfile", "shutil.copymode", "shutil.copystat", "shutil.move",
    "shutil.chown", "shutil.rmtree", "tempfile.mkstemp",
})
_RESULT_MARKER_PREFIX = "__SANDBOX_RESULT_"
_JOB_HANDLE = None


def _minimal_env() -> dict[str, str]:
    keys = ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "PATH", "LANG", "LC_ALL")
    return {key: os.environ[key] for key in keys if key in os.environ}


def _fingerprint(df) -> dict:
    import pandas as pd

    try:
        hashed = pd.util.hash_pandas_object(df, index=True).values.tobytes()
        digest = hashlib.sha256(hashed).hexdigest()[:16]
    except Exception:
        digest = hashlib.sha256(pickle.dumps(df, protocol=5)).hexdigest()[:16]
    return {
        "rows": int(len(df)),
        "columns": [str(column) for column in df.columns],
        "sha256": digest,
    }


def _as_frames(tables) -> dict:
    import pandas as pd

    if isinstance(tables, pd.DataFrame):
        return {"df": tables}
    if isinstance(tables, dict):
        frames = {}
        for name, frame in tables.items():
            if frame is None:
                continue
            frames[str(name)] = frame if isinstance(frame, pd.DataFrame) else pd.DataFrame(frame)
        return frames
    return {"df": pd.DataFrame(tables)}


def run_code(
    code: str,
    tables,
    primary: str | None = None,
    *,
    timeout_s: float = 10,
    memory_mb: int = 512,
    max_rows: int = 50,
    max_text: int = 2000,
    max_output_bytes: int = 1_000_000,
) -> dict:
    """Execute ``code`` against read-only table snapshots in a fresh subprocess."""
    frames = _as_frames(tables)
    timeout_s = max(0.05, float(timeout_s))
    memory_mb = max(64, int(memory_mb))
    started = time.perf_counter()
    fingerprints = {name: _fingerprint(frame) for name, frame in frames.items()}
    base_meta = {
        "runner": "subprocess",
        "timeout_s": timeout_s,
        "memory_mb": memory_mb,
        "network": "blocked",
        "imports": "restricted",
        "code_sha256": hashlib.sha256(code.encode("utf-8")).hexdigest()[:16],
        "tables": fingerprints,
    }
    if not frames:
        return {
            "type": "error",
            "value": "No table loaded for code execution.",
            "meta": {**base_meta, "duration_ms": 0.0},
        }
    primary = str(primary) if primary in frames else next(iter(frames))
    payload = pickle.dumps(
        {
            "code": code,
            "tables": frames,
            "primary": primary,
            "max_rows": int(max_rows),
            "max_text": int(max_text),
            "max_output_bytes": int(max_output_bytes),
        },
        protocol=pickle.HIGHEST_PROTOCOL,
    )
    marker = f"{_RESULT_MARKER_PREFIX}{secrets.token_hex(12)}__"
    command = [
        sys.executable, "-I", "-X", "utf8", os.path.abspath(__file__),
        str(memory_mb), marker,
    ]
    creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    try:
        proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_minimal_env(),
            creationflags=creationflags,
        )
    except OSError as exc:
        return {
            "type": "error",
            "value": f"Sandbox failed to start: {exc}",
            "meta": {**base_meta, "duration_ms": round((time.perf_counter() - started) * 1000, 1)},
        }

    timed_out = False
    try:
        stdout, stderr = proc.communicate(payload, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        proc.kill()
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            stdout, stderr = b"", b""
    meta = {**base_meta, "duration_ms": round((time.perf_counter() - started) * 1000, 1)}
    if timed_out:
        return {"type": "error", "value": f"Execution timed out after {timeout_s:g}s", "meta": meta}

    text = stdout.decode("utf-8", errors="replace")
    index = text.rfind(marker)
    if index >= 0:
        try:
            result = json.loads(text[index + len(marker):])
        except json.JSONDecodeError:
            result = None
        if isinstance(result, dict) and "type" in result:
            result["meta"] = meta
            return result
    error_text = stderr.decode("utf-8", errors="replace")
    lowered = error_text.lower()
    if (
        "memoryerror" in lowered
        or "cannot allocate memory" in lowered
        or "unable to allocate" in lowered
        or "out of memory" in lowered
        or proc.returncode == -9
    ):
        message = f"Execution exceeded the memory limit of {memory_mb} MB"
    else:
        message = f"Execution failed in the sandbox (exit code {proc.returncode})"
    return {"type": "error", "value": message, "meta": meta}


# ---------------------------------------------------------------------------
# Child process (stdlib only until the memory limit is applied)
# ---------------------------------------------------------------------------

def _apply_memory_limit(memory_mb: int) -> None:
    if os.name == "nt":
        import ctypes
        import ctypes.wintypes as wt

        class BasicLimit(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class ExtendedLimit(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimit),
                ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [wt.LPVOID, wt.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wt.HANDLE
        kernel32.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD]
        kernel32.SetInformationJobObject.restype = wt.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wt.BOOL
        kernel32.GetCurrentProcess.restype = wt.HANDLE

        limit = memory_mb * 1024 * 1024
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            raise RuntimeError("sandbox memory limit unavailable")
        info = ExtendedLimit()
        info.BasicLimitInformation.LimitFlags = 0x100 | 0x200  # PROCESS_MEMORY | JOB_MEMORY
        info.ProcessMemoryLimit = limit
        info.JobMemoryLimit = limit
        if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise RuntimeError("sandbox memory limit rejected")
        if not kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()):
            raise RuntimeError("sandbox memory limit could not be assigned")
        global _JOB_HANDLE
        _JOB_HANDLE = job
    else:
        import resource

        limit = memory_mb * 1024 * 1024
        # RLIMIT_AS covers the whole virtual address space, including the
        # libraries and BLAS arenas already mapped by pandas/numpy. Add the
        # current virtual size so the limit applies to the untrusted code's
        # allocations instead of blocking the interpreter's own imports.
        try:
            with open("/proc/self/statm", "r", encoding="ascii") as handle:
                virtual_pages = int(handle.read().split()[0])
            limit += virtual_pages * os.sysconf("SC_PAGE_SIZE")
        except Exception:
            pass
        _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        if hard != resource.RLIM_INFINITY:
            limit = min(limit, hard)
        resource.setrlimit(resource.RLIMIT_AS, (limit, hard))


def _make_audit_hook():
    write_flags = (
        os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
        | getattr(os, "O_EXCL", 0)
    )
    roots = []
    for entry in {sys.prefix, sys.base_prefix, *sys.path}:
        if entry and os.path.isdir(entry):
            normalized = os.path.normcase(os.path.abspath(entry))
            if normalized not in roots:
                roots.append(normalized)

    def in_library(path) -> bool:
        try:
            candidate = os.path.normcase(os.path.abspath(os.fspath(path)))
        except Exception:
            return False
        return any(
            candidate == root or candidate.startswith(root.rstrip(os.sep) + os.sep)
            for root in roots
        )

    def read_only(mode, flags) -> bool:
        if isinstance(mode, str) and any(ch in mode for ch in "wax+"):
            return False
        if isinstance(flags, int) and flags & write_flags:
            return False
        return True

    def hook(event, args):
        if event == "import":
            name = str(args[0] or "") if args else ""
            root = name.split(".")[0]
            if root and root not in _ALLOWED_ROOTS:
                raise ImportError(f"Import of '{name}' is not allowed in the sandbox")
            return
        if event == "open":
            path = args[0] if args else None
            mode = args[1] if len(args) > 1 else None
            flags = args[2] if len(args) > 2 else 0
            if isinstance(path, (str, bytes, os.PathLike)) and read_only(mode, flags) and in_library(path):
                return
            raise PermissionError("Filesystem access is disabled in the sandbox")
        if event in ("os.listdir", "os.scandir"):
            path = args[0] if args else None
            if isinstance(path, (str, bytes, os.PathLike)) and in_library(path):
                return
            raise PermissionError("Filesystem access is disabled in the sandbox")
        if event.startswith(_NETWORK_PREFIXES):
            raise PermissionError("Network access is disabled in the sandbox")
        if event in _BLOCKED_EVENTS or event.startswith(("ctypes.", "subprocess.")):
            raise PermissionError("This operation is disabled in the sandbox")
        if event in _FS_MUTATION_EVENTS:
            raise PermissionError("Filesystem modification is disabled in the sandbox")

    return hook


def _jsonable(value, pd, np, max_text: int):
    if value is None or value is pd.NaT or value is pd.NA:
        return None
    if isinstance(value, str):
        return value[:max_text]
    if isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, np.generic):
        return _jsonable(value.item(), pd, np, max_text)
    if isinstance(value, pd.Timestamp):
        return None if pd.isna(value) else value.isoformat()
    if isinstance(value, (pd.Timedelta,)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_jsonable(item, pd, np, max_text) for item in value]
    if isinstance(value, dict):
        return {str(key): _jsonable(item, pd, np, max_text) for key, item in value.items()}
    try:
        import datetime as _dt
        if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
            return value.isoformat()
    except Exception:
        pass
    try:
        if pd.isna(value):
            return None
    except Exception:
        pass
    return str(value)[:max_text]


def _format_result(result, pd, np, max_rows: int, max_text: int) -> dict:
    if result is None:
        return {"type": "none", "value": "Code ran but no `result` variable was set."}
    if isinstance(result, pd.DataFrame):
        total = int(len(result))
        view = result.head(max_rows)
        rows = [
            [_jsonable(value, pd, np, max_text) for value in row]
            for row in view.itertuples(index=False, name=None)
        ]
        return {
            "type": "table",
            "columns": [str(column) for column in view.columns],
            "rows": rows,
            "total_rows": total,
            "truncated": total > max_rows,
        }
    if isinstance(result, pd.Series):
        total = int(len(result))
        view = result.head(max_rows)
        name = view.name if view.name is not None else "value"
        rows = [[_jsonable(value, pd, np, max_text)] for value in view.tolist()]
        return {
            "type": "table",
            "columns": [str(name)],
            "rows": rows,
            "total_rows": total,
            "truncated": total > max_rows,
        }
    if isinstance(result, (int, float, np.integer, np.floating)):
        number = float(result)
        if not math.isfinite(number):
            return {"type": "text", "value": str(number)}
        return {"type": "number", "value": number}
    return {"type": "text", "value": str(result)[:max_text]}


def _child_main() -> None:
    memory_mb = int(sys.argv[1])
    marker = sys.argv[2]
    if os.name == "nt":
        # Windows Job Objects cap committed memory, so applying the limit
        # before importing pandas/numpy is safe.
        _apply_memory_limit(memory_mb)

    import builtins
    import importlib
    import pandas as pd
    import numpy as np

    payload = pickle.loads(sys.stdin.buffer.read())
    code = str(payload.get("code", ""))
    primary = payload.get("primary")
    raw_frames = payload.get("tables") or {}
    max_rows = int(payload.get("max_rows", 50))
    max_text = int(payload.get("max_text", 2000))
    max_output_bytes = int(payload.get("max_output_bytes", 1_000_000))

    frozen = {}
    for name, frame in raw_frames.items():
        if isinstance(frame, pd.DataFrame):
            for block in frame._mgr.blocks:
                try:
                    block.values.flags.writeable = False
                except Exception:
                    pass
            frozen[str(name)] = frame
    if primary not in frozen:
        primary = next(iter(frozen), None)
    df = frozen.get(primary)
    from types import MappingProxyType
    tables = MappingProxyType(frozen)

    for module in sorted(_SAFE_STDLIB):
        try:
            importlib.import_module(module)
        except Exception:
            pass

    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        root = str(name).split(".")[0]
        if level != 0 or root not in _ALLOWED_ROOTS:
            raise ImportError(f"Import of '{name}' is not allowed in the sandbox")
        return real_import(name, globals, locals, fromlist, level)

    safe_builtins = {
        "__import__": guarded_import,
        "len": len, "range": range, "int": int, "float": float, "str": str,
        "bool": bool, "list": list, "dict": dict, "tuple": tuple, "set": set,
        "sorted": sorted, "round": round, "abs": abs, "sum": sum, "min": min,
        "max": max, "enumerate": enumerate, "zip": zip, "map": map,
        "filter": filter, "any": any, "all": all, "reversed": reversed,
        "slice": slice, "isinstance": isinstance, "print": lambda *a, **k: None,
        "True": True, "False": False, "None": None,
        "Exception": Exception, "ValueError": ValueError, "TypeError": TypeError,
        "KeyError": KeyError, "IndexError": IndexError,
        "ZeroDivisionError": ZeroDivisionError, "MemoryError": MemoryError,
    }
    namespace = {
        "__builtins__": safe_builtins,
        "pd": pd, "np": np, "df": df, "tables": tables,
    }
    if os.name != "nt":
        # POSIX RLIMIT_AS is applied after trusted imports so pandas/numpy
        # can map their libraries before the untrusted code budget starts.
        _apply_memory_limit(memory_mb)
    result = None
    try:
        sys.addaudithook(_make_audit_hook())
        compiled = compile(code, "<sandbox>", "exec")
        exec(compiled, namespace)
        result = _format_result(namespace.get("result"), pd, np, max_rows, max_text)
    except MemoryError:
        result = {"type": "error", "value": f"MemoryError: memory limit of {memory_mb} MB exceeded"}
    except BaseException as exc:
        result = {"type": "error", "value": f"{type(exc).__name__}: {exc}"[:max_text]}
    encoded = json.dumps(result, allow_nan=False, separators=(",", ":"), ensure_ascii=False, default=str)
    if len(encoded.encode("utf-8")) > max_output_bytes:
        result = {"type": "error", "value": f"Result too large to return (limit {max_output_bytes} bytes)."}
        encoded = json.dumps(result, allow_nan=False, separators=(",", ":"))
    sys.stdout.buffer.write((marker + encoded).encode("utf-8"))
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    _child_main()
