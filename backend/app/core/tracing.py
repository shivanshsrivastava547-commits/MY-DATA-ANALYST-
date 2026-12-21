"""LangSmith observability for the Data Analytics Agent pipeline.

The backend calls LLM providers through their SDKs directly (not through
LangChain/LangGraph), so tracing is wired at two levels:

1. ``wrap_anthropic`` / ``wrap_gemini`` - every LLM call made through
   ``app.core.llm.get_llm_client()`` is captured as an LLM run (model, prompt,
   response, token usage, latency, errors). Anthropic/Bedrock use
   ``wrap_anthropic``; Google AI Studio / Gemini uses ``wrap_gemini``.
2. ``@traced`` / ``trace_stage`` - pipeline steps and API endpoints become
   chain/tool spans that nest the LLM runs underneath them.
3. Flow traces (``start_flow_trace`` / ``flow_context`` /
   ``finish_flow_trace``) - the whole analysis flow (upload -> analysis ->
   cleaning review -> charts -> insights -> chat) spans multiple HTTP
   requests. A root run is created at upload time and its reference
   (dotted order) is stored next to the job/analysis. Every later request
   re-attaches to that root, so all steps appear in ONE LangSmith trace.

Configuration (read through ``app.core.config.settings`` / environment):

    LANGSMITH_TRACING=true
    LANGSMITH_API_KEY=lsv2_...
    LANGSMITH_PROJECT=data-analytics-agent
    LANGSMITH_ENDPOINT=https://api.smith.langchain.com   (US default; use your
        account's regional data plane, e.g. https://aws.api.smith.langchain.com,
        https://eu.api.smith.langchain.com or https://apac.api.smith.langchain.com)

When tracing is disabled, the API key is missing, or ``langsmith`` is not
installed, every helper degrades to a no-op so the app keeps working.
"""

from __future__ import annotations

import inspect
import logging
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from time import perf_counter
from typing import Any, Callable, Optional, TypeVar

from app.core.config import settings

logger = logging.getLogger(__name__)

try:  # langsmith is optional at runtime - never break the app if it is absent
    from langsmith import (
        RunTree,
        get_current_run_tree,
        trace,
        traceable,
        tracing_context,
    )
    from langsmith.wrappers import wrap_anthropic

    LANGSMITH_AVAILABLE = True
except Exception:  # pragma: no cover - exercised only when the package is missing
    RunTree = None  # type: ignore[assignment]
    get_current_run_tree = None  # type: ignore[assignment]
    trace = None  # type: ignore[assignment]
    traceable = None  # type: ignore[assignment]
    tracing_context = None  # type: ignore[assignment]
    wrap_anthropic = None  # type: ignore[assignment]
    LANGSMITH_AVAILABLE = False

try:
    from langsmith.wrappers import wrap_gemini
except Exception:  # pragma: no cover - older langsmith or missing optional import
    wrap_gemini = None  # type: ignore[assignment]


F = TypeVar("F", bound=Callable[..., Any])

_TRUTHY = {"1", "true", "yes", "on", "y"}
_configured_enabled = False


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in _TRUTHY


def _resolve_langsmith_config() -> tuple[bool, str, str, str]:
    """Read LangSmith settings with legacy LANGCHAIN_* env var fallbacks."""
    tracing = (
        _truthy(getattr(settings, "LANGSMITH_TRACING", False))
        or _truthy(getattr(settings, "LANGCHAIN_TRACING_V2", False))
        or _truthy(os.getenv("LANGSMITH_TRACING"))
        or _truthy(os.getenv("LANGCHAIN_TRACING_V2"))
    )
    api_key = (
        getattr(settings, "LANGSMITH_API_KEY", "")
        or getattr(settings, "LANGCHAIN_API_KEY", "")
        or os.getenv("LANGSMITH_API_KEY", "")
        or os.getenv("LANGCHAIN_API_KEY", "")
    ).strip()
    project = (
        getattr(settings, "LANGSMITH_PROJECT", "")
        or getattr(settings, "LANGCHAIN_PROJECT", "")
        or os.getenv("LANGSMITH_PROJECT", "")
        or os.getenv("LANGCHAIN_PROJECT", "")
        or "data-analytics-agent"
    ).strip()
    endpoint = (
        getattr(settings, "LANGSMITH_ENDPOINT", "")
        or os.getenv("LANGSMITH_ENDPOINT", "")
        or "https://api.smith.langchain.com"
    ).strip()
    return tracing, api_key, project, endpoint


def configure_langsmith() -> bool:
    """Export LangSmith settings to ``os.environ`` so the SDK picks them up.

    Returns True only when tracing is requested, an API key is present and the
    ``langsmith`` package is importable.
    """
    global _configured_enabled

    tracing, api_key, project, endpoint = _resolve_langsmith_config()
    _configured_enabled = bool(LANGSMITH_AVAILABLE and tracing and api_key)
    if not _configured_enabled:
        return False

    os.environ["LANGSMITH_TRACING"] = "true"
    os.environ["LANGSMITH_API_KEY"] = api_key
    os.environ["LANGSMITH_PROJECT"] = project
    if endpoint:
        os.environ["LANGSMITH_ENDPOINT"] = endpoint
    # Legacy names, kept for older SDKs / tools that still read LANGCHAIN_* vars.
    os.environ.setdefault("LANGCHAIN_TRACING_V2", "true")
    os.environ.setdefault("LANGCHAIN_API_KEY", api_key)
    os.environ.setdefault("LANGCHAIN_PROJECT", project)

    logger.info("LangSmith tracing enabled (project=%s, endpoint=%s)", project, endpoint)
    return True


def is_langsmith_enabled() -> bool:
    """Whether LLM calls and pipeline spans are currently being traced."""
    return _configured_enabled


def traced(name: str, run_type: str = "chain", **traceable_kwargs: Any) -> Callable[[F], F]:
    """Decorator that wraps a function in a LangSmith run.

    Falls back to the original function when ``langsmith`` is unavailable.
    Supports ``process_inputs`` / ``process_outputs`` (passed through to
    ``langsmith.traceable``) to keep large or sensitive payloads out of traces.
    """

    def decorator(fn: F) -> F:
        if not LANGSMITH_AVAILABLE:
            return fn
        try:
            wrapped = traceable(name=name, run_type=run_type, **traceable_kwargs)(fn)
            # ``langsmith.traceable`` adds an extra keyword-only ``config=None``
            # to the exposed signature. FastAPI reads route signatures to build
            # request validation, so restore the exact original signature.
            try:
                wrapped.__signature__ = inspect.signature(fn)  # type: ignore[attr-defined]
            except (TypeError, ValueError):
                pass
            return wrapped
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("LangSmith: could not trace %s: %s", name, exc)
            return fn

    return decorator


@contextmanager
def trace_stage(
    name: str,
    *,
    run_type: str = "chain",
    inputs: Optional[dict] = None,
    metadata: Optional[dict] = None,
    tags: Optional[list[str]] = None,
):
    """Record a nested step inside the active traced function.

    Used to split long steps (e.g. ``eda.run_eda``) into readable phases without
    refactoring them into separate functions. Automatically adds ``duration_ms``
    to the stage metadata. Yields the active ``RunTree`` (or None when tracing
    is disabled) and does no I/O in that case.
    """
    if not LANGSMITH_AVAILABLE or trace is None or not is_langsmith_enabled():
        yield None
        return
    started = perf_counter()
    try:
        ctx = trace(
            name=name,
            run_type=run_type,
            inputs=_clean_values(inputs) or None,
            metadata=_clean_values(metadata) or None,
            tags=[t for t in (tags or []) if t] or None,
        )
    except Exception as exc:  # pragma: no cover - tracing must never break the app
        logger.warning("LangSmith: could not start stage %s: %s", name, exc)
        yield None
        return
    with ctx as run:
        try:
            yield run
        finally:
            if run is not None:
                try:
                    run.add_metadata({"duration_ms": elapsed_ms(started)})
                except Exception:
                    pass


def elapsed_ms(started_at: float) -> float:
    """Milliseconds since a ``time.perf_counter()`` mark, rounded for metadata."""
    return round((perf_counter() - started_at) * 1000, 1)


def wrap_llm_client(client: Any, provider: Optional[str] = None) -> Any:
    """Wrap an LLM SDK client so its calls are traced in LangSmith.

    Supports Anthropic / AnthropicBedrock (``wrap_anthropic``) and Google Gen AI
    clients (``wrap_gemini``). Falls back to a proxy that strips
    ``langsmith_extra`` when tracing is unavailable or wrapping fails.
    """
    if not LANGSMITH_AVAILABLE:
        return _strip_extra_proxy(client)
    try:
        is_gemini = provider == "gemini" or (
            provider is None
            and hasattr(client, "models")
            and hasattr(client.models, "generate_content")
        )
        if is_gemini:
            if wrap_gemini is None:
                return _strip_extra_proxy(client)
            return wrap_gemini(client, chat_name="Gemini")
        if wrap_anthropic is not None and hasattr(client, "messages") and hasattr(client.messages, "create"):
            return wrap_anthropic(client, chat_name="Claude")
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("LangSmith: could not wrap %s client: %s", provider or type(client).__name__, exc)
    return _strip_extra_proxy(client)


class _StripExtraMessages:
    """Proxy used when langsmith is not installed: drops ``langsmith_extra``."""

    def __init__(self, messages: Any):
        self._messages = messages

    def __getattr__(self, item: str) -> Any:
        return getattr(self._messages, item)

    def create(self, *args: Any, **kwargs: Any) -> Any:
        kwargs.pop("langsmith_extra", None)
        return self._messages.create(*args, **kwargs)


class _StripExtraClient:
    def __init__(self, client: Any):
        self._client = client
        self.messages = _StripExtraMessages(client.messages)

    def __getattr__(self, item: str) -> Any:
        return getattr(self._client, item)


def _strip_extra_proxy(client: Any) -> Any:
    try:
        if hasattr(client, "messages") and hasattr(client.messages, "create"):
            return _StripExtraClient(client)
    except Exception:
        pass
    return client


def add_trace_metadata(**metadata: Any) -> None:
    """Attach metadata (ids, counts, decisions) to the currently active run."""
    if not LANGSMITH_AVAILABLE or get_current_run_tree is None:
        return
    clean = {k: v for k, v in metadata.items() if v is not None}
    if not clean:
        return
    try:
        run = get_current_run_tree()
        if run is not None:
            run.add_metadata(clean)
    except Exception:  # pragma: no cover - tracing must never break the app
        pass


def add_trace_tags(*tags: str) -> None:
    """Attach tags to the currently active run."""
    if not LANGSMITH_AVAILABLE or get_current_run_tree is None:
        return
    clean = [t for t in tags if t]
    if not clean:
        return
    try:
        run = get_current_run_tree()
        if run is not None:
            run.add_tags(clean)
    except Exception:  # pragma: no cover
        pass


def add_trace_metric(name: str, value: Any, *, op: str = "sum") -> None:
    """Accumulate a numeric metric on the active run (no-op outside a traced run).

    ``op`` is ``"sum"``, ``"max"``, or ``"last"``. Used for low-level things like
    job-file I/O so untraced status polling never creates its own traces.
    """
    if not LANGSMITH_AVAILABLE or get_current_run_tree is None or value is None:
        return
    try:
        run = get_current_run_tree()
        if run is None:
            return
        meta = ((run.extra or {}).get("metadata") or {}) if isinstance(run.extra, dict) else {}
        current = meta.get(name)
        numeric = isinstance(value, (int, float)) and not isinstance(value, bool)
        if op == "sum" and numeric and isinstance(current, (int, float)):
            value = round(current + value, 1)
        elif op == "max" and numeric and isinstance(current, (int, float)):
            value = max(current, value)
        run.add_metadata({name: value})
    except Exception:  # pragma: no cover - tracing must never break the app
        pass


def _clean_values(values: Optional[dict]) -> dict:
    return {k: v for k, v in (values or {}).items() if v is not None}


def start_flow_trace(
    name: str,
    *,
    inputs: Optional[dict] = None,
    metadata: Optional[dict] = None,
    tags: Optional[list[str]] = None,
) -> Optional[dict]:
    """Create and post a root run that later HTTP requests can attach to.

    Returns a JSON-serialisable reference (stored next to the job/analysis),
    or ``None`` when tracing is disabled.
    """
    if not LANGSMITH_AVAILABLE or RunTree is None or not is_langsmith_enabled():
        return None
    try:
        clean_tags = [t for t in (tags or []) if t]
        clean_meta = _clean_values(metadata)
        root = RunTree(
            name=name,
            run_type="chain",
            inputs=_clean_values(inputs) or None,
            start_time=datetime.now(timezone.utc),
            tags=clean_tags or None,
        )
        if clean_meta:
            root.add_metadata(clean_meta)
        root.post()
        return {
            "id": str(root.id),
            "trace_id": str(root.trace_id),
            "dotted_order": root.dotted_order,
            "name": name,
            "start_time": root.start_time.isoformat(),
            "tags": clean_tags,
            "metadata": clean_meta,
        }
    except Exception as exc:  # tracing must never break the request
        logger.warning("LangSmith: could not start flow trace: %s", exc)
        return None


def _reconstruct_flow_root(flow: Optional[dict]):
    """Rebuild the flow root run from its stored dotted order (no network I/O)."""
    if not LANGSMITH_AVAILABLE or RunTree is None or not is_langsmith_enabled():
        return None
    if not isinstance(flow, dict) or not flow.get("dotted_order"):
        return None
    kwargs: dict[str, Any] = {}
    if flow.get("name"):
        kwargs["name"] = flow["name"]
    if flow.get("start_time"):
        try:
            kwargs["start_time"] = datetime.fromisoformat(flow["start_time"])
        except ValueError:
            pass
    if flow.get("tags"):
        kwargs["tags"] = list(flow["tags"])
    return RunTree.from_dotted_order(flow["dotted_order"], **kwargs)


def finish_flow_trace(
    flow: Optional[dict],
    *,
    outputs: Optional[dict] = None,
    metadata: Optional[dict] = None,
    error: Optional[str] = None,
) -> bool:
    """Finalise the flow root: set its end time, outputs and metadata once.

    LangSmith accepts only ONE update payload per run (a second PATCH returns
    HTTP 409 "Duplicate run update requests"), so this must be called exactly
    once per flow - when the analysis pipeline is done (insights ready / fatal
    error). Steps that happen afterwards (e.g. chat) are children of this run
    and still belong to the same trace. Returns True if the update was sent.
    """
    if not isinstance(flow, dict) or flow.get("finalized"):
        return False
    root = _reconstruct_flow_root(flow)
    if root is None:
        return False
    try:
        merged_meta = dict(flow.get("metadata") or {})
        merged_meta.update(_clean_values(metadata))
        if merged_meta:
            root.add_metadata(merged_meta)
        flow["metadata"] = merged_meta  # keep the caller's copy up to date
        root.end(outputs=_clean_values(outputs) or None, error=error)
        root.patch()
        flow["finalized"] = True
        return True
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("LangSmith: could not finish flow trace: %s", exc)
        return False


@contextmanager
def flow_context(flow: Optional[dict]):
    """Bind the stored flow root as parent for everything traced in this block."""
    if (
        not LANGSMITH_AVAILABLE
        or tracing_context is None
        or not is_langsmith_enabled()
        or not isinstance(flow, dict)
        or not flow.get("dotted_order")
    ):
        yield None
        return
    try:
        ctx = tracing_context(parent=flow["dotted_order"])
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("LangSmith: could not bind flow trace: %s", exc)
        yield None
        return
    with ctx:
        yield flow


# Configure once on import so any module that imports tracing gets env ready
# before the first LLM call is made.
configure_langsmith()
