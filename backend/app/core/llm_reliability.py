"""LLM reliability layer: fallback, response cache, schema validation, budgets.

Every provider client returned by ``app.core.llm.get_llm_client`` is wrapped so
existing call sites keep using the Anthropic-style ``messages.create`` surface:

- transient/any provider failure falls back from Gemini to Claude when a
  fallback client is configured (primary is still tried first, so existing
  retry/backoff behavior is kept);
- successful validated replies are cached by (provider, model, prompt, schema)
  with TTL and bounded LRU eviction;
- every reply is validated with Pydantic: prose replies use ``TextReply`` and
  structured calls pass a strict schema such as ``CleaningPlan`` or
  ``DqExplanation``; invalid replies trigger fallback and then raise
  ``LLMValidationError``;
- provider attempts, tokens, estimated cost, errors, fallbacks and cache hits
  are tracked per stage/provider with per-minute rate and daily budget limits
  (estimated pricing; override limits through ``settings``).
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, RootModel, ValidationError

from app.core.config import settings
from app.core.tracing import add_trace_metadata

# ---------------------------------------------------------------------------
# Strict Pydantic response schemas
# ---------------------------------------------------------------------------

class TextReply(BaseModel):
    """Validated envelope for prose/completion replies."""

    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=200_000)


class CleaningPlanStep(BaseModel):
    """One cleaning action proposed by the EDA agent."""

    model_config = ConfigDict(extra="allow")
    action: str = Field(min_length=1)
    column: str | None = None
    reason: str | None = None
    value: Any = None
    lower_bound: float | None = None
    upper_bound: float | None = None


class CleaningPlan(RootModel[list[CleaningPlanStep]]):
    """Strict JSON array of cleaning steps."""


class ColumnDecision(BaseModel):
    """Per-column decision object used by type/date/category/outlier prompts."""

    model_config = ConfigDict(extra="allow")
    action: str | None = None
    reason: str | None = None
    dayfirst: bool | None = None
    strip_chars: str | None = None
    assessment: str | None = None
    mappings: dict[str, str] | None = None


class ColumnDecisionMap(RootModel[dict[str, ColumnDecision]]):
    """JSON object mapping column names to decision objects."""


class DqExplanation(BaseModel):
    """Structured explanation of deterministic DQ findings."""

    model_config = ConfigDict(extra="forbid")
    summary: str = Field(min_length=1)
    table_notes: dict[str, str]
    priority_fixes: list[str]
    caveats: list[str]


class LLMValidationError(RuntimeError):
    """Raised when every provider reply fails strict schema validation."""


class LLMRateLimitError(RuntimeError):
    """Raised before a provider call when the per-minute request cap is hit."""

    status_code = 429


class LLMBudgetExceeded(RuntimeError):
    """Raised before a provider call when the daily cost budget is exhausted."""


# ---------------------------------------------------------------------------
# Token/cost and request tracking
# ---------------------------------------------------------------------------

# Estimated USD per 1M tokens (input, output). Conservative list prices; enough
# for budget guardrails and observability, not for billing.
_PRICING_PER_MILLION = {
    "gemini": (0.10, 0.40),
    "anthropic": (1.00, 5.00),
    "bedrock": (1.00, 5.00),
}
_WINDOW_SECONDS = 60.0


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _estimate_tokens(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, (list, dict)):
        value = json.dumps(value, default=str)
    return max(0, int(round(len(str(value)) / 4)))


def _extract_usage(response: Any, prompt_text: str, reply_text: str) -> tuple[int, int]:
    usage = getattr(response, "usage", None)
    if usage is None:
        raw = getattr(response, "raw_response", None)
        usage = getattr(raw, "usage_metadata", None)
    input_tokens = int(
        getattr(usage, "input_tokens", 0)
        or getattr(usage, "prompt_token_count", 0)
        or 0
    ) if usage is not None else 0
    output_tokens = int(
        getattr(usage, "output_tokens", 0)
        or getattr(usage, "candidates_token_count", 0)
        or 0
    ) if usage is not None else 0
    if input_tokens <= 0:
        input_tokens = _estimate_tokens(prompt_text)
    if output_tokens <= 0:
        output_tokens = _estimate_tokens(reply_text)
    return input_tokens, output_tokens


def _estimate_cost(provider: str, input_tokens: int, output_tokens: int) -> float:
    input_rate, output_rate = _PRICING_PER_MILLION.get(provider, (0.5, 1.5))
    return round(
        input_tokens / 1_000_000 * input_rate + output_tokens / 1_000_000 * output_rate,
        6,
    )


class _ReliabilityTracker:
    def __init__(self):
        self._lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with getattr(self, "_lock", threading.RLock()):
            self.day = _today()
            self._reset_daily()
            self.requests = 0
            self.provider_calls = 0
            self.cache_hits = 0
            self.cache_misses = 0
            self.fallbacks = 0
            self.errors = 0
            self.input_tokens = 0
            self.output_tokens = 0
            self.cost_usd = 0.0
            self.daily_cost_usd = 0.0
            self.rate_limited = 0
            self.budget_exceeded = 0
            self.by_provider: dict[str, dict[str, Any]] = {}
            self.by_stage: dict[str, dict[str, Any]] = {}
            self.errors_by_class: dict[str, int] = {}
            self.recent_errors: list[dict[str, Any]] = []

    def _reset_daily(self) -> None:
        self.request_times: deque[float] = deque()
        self.daily_cost_usd = 0.0

    def _ensure_day(self) -> None:
        today = _today()
        if today != self.day:
            self.day = today
            self._reset_daily()

    def check_limits(self) -> None:
        with self._lock:
            self._ensure_day()
            rate_limit = int(getattr(settings, "LLM_RATE_LIMIT_PER_MINUTE", 60) or 0)
            now = time.time()
            while self.request_times and now - self.request_times[0] > _WINDOW_SECONDS:
                self.request_times.popleft()
            if rate_limit > 0 and len(self.request_times) >= rate_limit:
                self.rate_limited += 1
                raise LLMRateLimitError(
                    f"LLM rate limit reached ({rate_limit} requests/minute); try again shortly."
                )
            budget = float(getattr(settings, "LLM_DAILY_BUDGET_USD", 0.0) or 0.0)
            if budget > 0 and self.daily_cost_usd >= budget:
                self.budget_exceeded += 1
                raise LLMBudgetExceeded(
                    f"LLM daily budget reached (${budget:.4f}); reset LLM_DAILY_BUDGET_USD to continue."
                )

    def _stage(self, stage: str) -> dict[str, Any]:
        return self.by_stage.setdefault(stage, {
            "requests": 0, "provider_calls": 0, "errors": 0, "cache_hits": 0,
            "fallbacks": 0, "input_tokens": 0, "output_tokens": 0,
            "cost_usd": 0.0, "total_latency_ms": 0.0, "max_latency_ms": 0.0,
        })

    def _provider(self, provider: str) -> dict[str, Any]:
        return self.by_provider.setdefault(provider, {
            "calls": 0, "errors": 0, "fallbacks": 0,
            "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
        })

    def record_cache_hit(self, stage: str, provider: str, model: str) -> None:
        with self._lock:
            self._ensure_day()
            self.requests += 1
            self.cache_hits += 1
            self._stage(stage)["requests"] += 1
            self._stage(stage)["cache_hits"] += 1

    def record_provider_start(self, stage: str, provider: str, model: str) -> None:
        with self._lock:
            self._ensure_day()
            self.request_times.append(time.time())
            self.provider_calls += 1
            self._stage(stage)["provider_calls"] += 1
            self._provider(provider)["calls"] += 1

    def record_error(
        self, stage: str, provider: str, error_class: str,
        latency_ms: float, message: str = "",
    ) -> None:
        with self._lock:
            self.errors += 1
            self._stage(stage)["errors"] += 1
            self._stage(stage)["total_latency_ms"] += latency_ms
            self._stage(stage)["max_latency_ms"] = max(
                self._stage(stage)["max_latency_ms"], latency_ms
            )
            self._provider(provider)["errors"] += 1
            self.errors_by_class[error_class] = self.errors_by_class.get(error_class, 0) + 1
            self.recent_errors.append({
                "at": datetime.now(timezone.utc).isoformat(),
                "stage": stage, "provider": provider, "error_class": error_class,
                "latency_ms": round(latency_ms, 1), "message": str(message)[:200],
            })
            self.recent_errors = self.recent_errors[-20:]

    def record_success(
        self, stage: str, provider: str, model: str,
        input_tokens: int, output_tokens: int, cost_usd: float,
        latency_ms: float, *, fallback_used: bool = False, cache_miss: bool = True,
    ) -> None:
        with self._lock:
            self._ensure_day()
            self.requests += 1
            if cache_miss:
                self.cache_misses += 1
            self.input_tokens += input_tokens
            self.output_tokens += output_tokens
            self.cost_usd = round(self.cost_usd + cost_usd, 6)
            self.daily_cost_usd = round(self.daily_cost_usd + cost_usd, 6)
            if fallback_used:
                self.fallbacks += 1
            stage_stats = self._stage(stage)
            stage_stats["requests"] += 1
            stage_stats["input_tokens"] += input_tokens
            stage_stats["output_tokens"] += output_tokens
            stage_stats["cost_usd"] = round(stage_stats["cost_usd"] + cost_usd, 6)
            stage_stats["total_latency_ms"] += latency_ms
            stage_stats["max_latency_ms"] = max(stage_stats["max_latency_ms"], latency_ms)
            if fallback_used:
                stage_stats["fallbacks"] += 1
            provider_stats = self._provider(provider)
            provider_stats["input_tokens"] += input_tokens
            provider_stats["output_tokens"] += output_tokens
            provider_stats["cost_usd"] = round(provider_stats["cost_usd"] + cost_usd, 6)
            if fallback_used:
                provider_stats["fallbacks"] += 1

    def snapshot(self, cache_entries: int = 0) -> dict[str, Any]:
        with self._lock:
            self._ensure_day()
            rate_limit = int(getattr(settings, "LLM_RATE_LIMIT_PER_MINUTE", 60) or 0)
            now = time.time()
            recent = sum(1 for stamp in self.request_times if now - stamp <= _WINDOW_SECONDS)
            by_stage = {}
            for name, item in self.by_stage.items():
                provider_calls = max(1, item["provider_calls"])
                by_stage[name] = {
                    **item,
                    "cost_usd": round(item["cost_usd"], 6),
                    "total_latency_ms": round(item["total_latency_ms"], 1),
                    "avg_latency_ms": round(item["total_latency_ms"] / max(1, item["requests"]), 1),
                    "max_latency_ms": round(item["max_latency_ms"], 1),
                    "error_rate": round(item["errors"] / provider_calls, 4),
                }
            by_provider = {
                name: {**item, "cost_usd": round(item["cost_usd"], 6)}
                for name, item in self.by_provider.items()
            }
            return {
                "day": self.day,
                "requests": self.requests,
                "provider_calls": self.provider_calls,
                "cache_hits": self.cache_hits,
                "cache_misses": self.cache_misses,
                "cache_hit_rate": round(self.cache_hits / max(1, self.cache_hits + self.cache_misses), 4),
                "cache_entries": cache_entries,
                "fallbacks": self.fallbacks,
                "errors": self.errors,
                "error_rate": round(self.errors / max(1, self.provider_calls), 4),
                "rate_limited": self.rate_limited,
                "budget_exceeded": self.budget_exceeded,
                "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
                "total_tokens": self.input_tokens + self.output_tokens,
                "cost_usd": round(self.cost_usd, 6),
                "daily_cost_usd": round(self.daily_cost_usd, 6),
                "daily_budget_usd": float(getattr(settings, "LLM_DAILY_BUDGET_USD", 0.0) or 0.0),
                "rate_limit_per_minute": rate_limit,
                "rate_limit_remaining": max(0, rate_limit - recent) if rate_limit > 0 else None,
                "by_provider": by_provider,
                "by_stage": by_stage,
                "errors_by_class": dict(self.errors_by_class),
                "recent_errors": list(self.recent_errors),
            }


_TRACKER = _ReliabilityTracker()


def reset_llm_reliability_state() -> None:
    """Clear tracker and response cache (used by tests / explicit resets)."""
    _TRACKER.reset()
    _CACHE.clear()


def get_llm_stats() -> dict[str, Any]:
    """Snapshot of LLM reliability/budget/rate/cost metrics."""
    return _TRACKER.snapshot(cache_entries=_CACHE.size())


# ---------------------------------------------------------------------------
# Response cache
# ---------------------------------------------------------------------------

class _ResponseCache:
    def __init__(self):
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def size(self) -> int:
        with self._lock:
            self._purge_expired()
            return len(self._entries)

    def _ttl(self) -> float:
        return max(0.0, float(getattr(settings, "LLM_CACHE_TTL_SECONDS", 3600) or 0))

    def _max_entries(self) -> int:
        return max(1, int(getattr(settings, "LLM_CACHE_MAX_ENTRIES", 256) or 1))

    def _purge_expired(self) -> None:
        ttl = self._ttl()
        if ttl <= 0:
            return
        now = time.time()
        expired = [key for key, (stamp, _) in self._entries.items() if now - stamp > ttl]
        for key in expired:
            self._entries.pop(key, None)

    def get(self, key: str) -> dict[str, Any] | None:
        ttl = self._ttl()
        if ttl <= 0 or not bool(getattr(settings, "LLM_CACHE_ENABLED", True)):
            return None
        with self._lock:
            self._purge_expired()
            item = self._entries.get(key)
            if item is None:
                return None
            self._entries.move_to_end(key)
            return item[1]

    def set(self, key: str, value: dict[str, Any]) -> None:
        if not bool(getattr(settings, "LLM_CACHE_ENABLED", True)) or self._ttl() <= 0:
            return
        with self._lock:
            self._purge_expired()
            self._entries[key] = (time.time(), value)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries():
                self._entries.popitem(last=False)


_CACHE = _ResponseCache()


# ---------------------------------------------------------------------------
# Response validation + helper
# ---------------------------------------------------------------------------

def _strip_json_fences(text: str) -> str:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw.strip("`")
        if raw.rstrip().endswith("```"):
            raw = raw.rstrip()[:-3].strip()
    return raw


def _parse_structured_text(text: str) -> Any:
    raw = _strip_json_fences(text)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        starts = [index for index in (raw.find("{"), raw.find("[")) if index != -1]
        if not starts:
            raise
        start = min(starts)
        end = max(raw.rfind("}"), raw.rfind("]"))
        if end <= start:
            raise
        return json.loads(raw[start:end + 1])


def validate_reply_text(text: str, schema: type[BaseModel] | None = None) -> None:
    """Raise ValueError/ValidationError when a reply violates its strict schema."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("LLM returned an empty reply")
    if schema is None:
        TextReply(text=text)
        return
    parsed = _parse_structured_text(text)
    schema.model_validate(parsed)


def _extract_text(response: Any) -> str:
    content = getattr(response, "content", None)
    if isinstance(content, list) and content:
        text = getattr(content[0], "text", None)
        if isinstance(text, str):
            return text
    text = getattr(response, "text", None)
    return text if isinstance(text, str) else ""


def _stage_from_extra(langsmith_extra: Any) -> str:
    if isinstance(langsmith_extra, dict):
        meta = langsmith_extra.get("metadata") or {}
        stage = meta.get("stage") or langsmith_extra.get("name")
        if stage:
            return str(stage)
    return "llm"


def _cache_key(provider: str, kwargs: dict[str, Any], schema: Any) -> str:
    payload = {
        "provider": provider,
        "model": kwargs.get("model"),
        "max_tokens": kwargs.get("max_tokens"),
        "system": kwargs.get("system"),
        "messages": kwargs.get("messages"),
        "temperature": kwargs.get("temperature"),
        "schema": getattr(schema, "__name__", None) if schema is not None else None,
    }
    encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class LLMResponse:
    """Provider-neutral successful reply handed to existing call sites."""

    def __init__(
        self,
        text: str,
        *, input_tokens: int = 0, output_tokens: int = 0,
        provider: str = "", model: str = "",
        cached: bool = False, fallback_used: bool = False,
    ):
        self.text = text
        self.content = [SimpleNamespace(text=text, type="text")]
        self.usage = SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens)
        self.provider = provider
        self.model = model
        self.cached = cached
        self.fallback_used = fallback_used


class _ReliableMessages:
    def __init__(self, owner: "ReliableLLMClient"):
        self._owner = owner

    def create(self, **kwargs: Any) -> LLMResponse:
        owner = self._owner
        response_schema = kwargs.pop("response_schema", None)
        use_cache = kwargs.pop("use_cache", True)
        langsmith_extra = kwargs.get("langsmith_extra")
        stage = _stage_from_extra(langsmith_extra)
        schema_name = getattr(response_schema, "__name__", None)
        prompt_text = json.dumps(
            {"system": kwargs.get("system"), "messages": kwargs.get("messages")}, default=str
        )

        cache_enabled = bool(getattr(settings, "LLM_CACHE_ENABLED", True)) and bool(use_cache)
        cache_key = _cache_key(owner.provider, kwargs, response_schema)
        if cache_enabled:
            cached = _CACHE.get(cache_key)
            if cached is not None:
                _TRACKER.record_cache_hit(stage, cached["provider"], cached["model"])
                add_trace_metadata(llm_cached=True, llm_stage=stage, llm_provider=cached["provider"])
                return LLMResponse(
                    cached["text"],
                    input_tokens=cached["input_tokens"],
                    output_tokens=cached["output_tokens"],
                    provider=cached["provider"], model=cached["model"],
                    cached=True, fallback_used=cached.get("fallback_used", False),
                )

        _TRACKER.check_limits()
        attempts = [(owner.provider, owner.model, owner.client), *owner.fallbacks]
        last_error: BaseException | None = None
        last_validation: Exception | None = None
        for attempt_index, (provider, model, client) in enumerate(attempts):
            attempt_kwargs = dict(kwargs)
            if model:
                attempt_kwargs["model"] = model
            if isinstance(langsmith_extra, dict):
                extra = dict(langsmith_extra)
                meta = dict(extra.get("metadata") or {})
                meta.update({
                    "provider": provider,
                    "model": model,
                    "stage": stage,
                    "attempt": attempt_index + 1,
                    "fallback_used": attempt_index > 0,
                })
                extra["metadata"] = meta
                attempt_kwargs["langsmith_extra"] = extra
            _TRACKER.record_provider_start(stage, provider, model)
            started = time.perf_counter()
            try:
                raw_response = client.messages.create(**attempt_kwargs)
            except Exception as exc:  # provider/transport failure
                latency = (time.perf_counter() - started) * 1000
                from app.core.llm import classify_llm_error
                error_class = classify_llm_error(exc)
                _TRACKER.record_error(stage, provider, error_class, latency, str(exc))
                add_trace_metadata(
                    llm_provider=provider, llm_model=model,
                    llm_fallback=attempt_index > 0, llm_error_class=error_class,
                )
                last_error = exc
                continue

            text = _extract_text(raw_response)
            try:
                validate_reply_text(text, response_schema)
            except Exception as exc:
                latency = (time.perf_counter() - started) * 1000
                _TRACKER.record_error(stage, provider, "validation_error", latency, str(exc))
                add_trace_metadata(
                    llm_provider=provider, llm_model=model,
                    llm_fallback=attempt_index > 0,
                    llm_error_class="validation_error",
                    llm_validation_schema=schema_name,
                )
                last_validation = exc
                last_error = LLMValidationError(
                    f"LLM reply failed schema validation"
                    + (f" ({schema_name})" if schema_name else "")
                    + f": {str(exc)[:300]}"
                )
                continue

            latency = (time.perf_counter() - started) * 1000
            input_tokens, output_tokens = _extract_usage(raw_response, prompt_text, text)
            cost = _estimate_cost(provider, input_tokens, output_tokens)
            fallback_used = attempt_index > 0
            _TRACKER.record_success(
                stage, provider, model, input_tokens, output_tokens, cost, latency,
                fallback_used=fallback_used, cache_miss=True,
            )
            if cache_enabled:
                _CACHE.set(cache_key, {
                    "text": text,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "provider": provider,
                    "model": model,
                    "fallback_used": fallback_used,
                })
            add_trace_metadata(
                llm_provider=provider, llm_model=model,
                llm_fallback=fallback_used, llm_cached=False,
                llm_input_tokens=input_tokens, llm_output_tokens=output_tokens,
                llm_cost_usd=cost,
            )
            return LLMResponse(
                text,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                provider=provider,
                model=model,
                cached=False,
                fallback_used=fallback_used,
            )

        if last_error is not None:
            if isinstance(last_error, LLMValidationError):
                raise last_error from last_validation
            raise last_error
        raise RuntimeError("No LLM provider configured")


class ReliableLLMClient:
    """Anthropic-style client with fallback, cache, validation and tracking."""

    def __init__(
        self,
        provider: str,
        client: Any,
        *,
        model: str = "",
        fallbacks: Optional[list[tuple[str, str, Any]]] = None,
    ):
        self.provider = provider
        self.client = client
        self.model = model
        self.fallbacks = list(fallbacks or [])
        self.messages = _ReliableMessages(self)

    def __getattr__(self, item: str) -> Any:
        return getattr(self.client, item)