"""LLM provider factory.

All agents talk to the LLM through the same small Anthropic-style surface::

    client = get_llm_client()
    resp = client.messages.create(
        model=get_llm_model(),
        max_tokens=500,
        system="...",            # optional
        messages=[{"role": "user", "content": "..."}],
        langsmith_extra={"name": llm_run_name("stage name")},
    )
    text = resp.content[0].text

Supported providers (``LLM_PROVIDER``):

- ``anthropic`` (default): Anthropic API via the Anthropic SDK
- ``bedrock``: AWS Bedrock via ``AnthropicBedrock``
- ``gemini`` (aliases ``google``, ``google-ai-studio``): Google AI Studio /
  Gemini API via the ``google-genai`` SDK, translated by ``gemini_adapter``

Every provider client is wrapped for LangSmith tracing in ``get_llm_client``.
"""

from __future__ import annotations

import os
from typing import Any, Optional

from app.core.config import settings
from app.core.tracing import wrap_llm_client

_GEMINI_ALIASES = {
    "gemini",
    "google",
    "google-ai-studio",
    "google_ai_studio",
    "googleaistudio",
    "ai-studio",
    "ai_studio",
}
_DEFAULT_MODELS = {
    "anthropic": "claude-haiku-4-5-20251001",
    "bedrock": "claude-haiku-4-5-20251001",
    "gemini": "gemini-3.5-flash-lite",
}
_PROVIDER_LABELS = {
    "anthropic": "Claude",
    "bedrock": "Claude",
    "gemini": "Gemini",
}


def get_llm_provider() -> str:
    """Return the normalized provider id: anthropic, bedrock or gemini."""
    raw = (getattr(settings, "LLM_PROVIDER", "") or "anthropic").strip().lower()
    if raw in _GEMINI_ALIASES:
        return "gemini"
    if raw == "bedrock":
        return "bedrock"
    return "anthropic"


def get_gemini_api_key() -> str:
    return (
        getattr(settings, "GEMINI_API_KEY", "")
        or getattr(settings, "GOOGLE_API_KEY", "")
        or os.getenv("GEMINI_API_KEY", "")
        or os.getenv("GOOGLE_API_KEY", "")
    ).strip()


def is_llm_configured() -> bool:
    provider = get_llm_provider()
    if provider == "bedrock":
        return bool(settings.AWS_ACCESS_KEY_ID and settings.AWS_SECRET_ACCESS_KEY)
    if provider == "gemini":
        return bool(get_gemini_api_key())
    return bool(settings.ANTHROPIC_API_KEY)


def _model_for_provider(provider: str) -> str:
    if provider == "gemini":
        model = getattr(settings, "GEMINI_MODEL", "") or ""
    else:
        model = getattr(settings, "ANTHROPIC_MODEL", "") or ""
    return model.strip() or _DEFAULT_MODELS.get(provider, _DEFAULT_MODELS["anthropic"])


def get_llm_model() -> str:
    """Model string for the active provider."""
    return _model_for_provider(get_llm_provider())


def get_llm_display_name() -> str:
    """Human-friendly provider label used in traces and UI status messages."""
    return _PROVIDER_LABELS.get(get_llm_provider(), "LLM")


def llm_run_name(stage: str) -> str:
    return f"{get_llm_display_name()}: {stage}"


def llm_trace_extra(
    stage: str,
    *,
    prompt_chars: Optional[int] = None,
    history_turns: Optional[int] = None,
    **metadata: Any,
) -> dict:
    """Build ``langsmith_extra`` for an LLM call (name, tags, reliability metadata)."""
    provider = get_llm_provider()
    model = get_llm_model()
    stage_tag = "-".join(stage.strip().lower().split())
    meta: dict[str, Any] = {
        "provider": provider,
        "model": model,
        "stage": stage,
        "attempt": 1,
    }
    if prompt_chars is not None:
        meta["prompt_chars"] = prompt_chars
    if history_turns is not None:
        meta["history_turns"] = history_turns
    meta.update({k: v for k, v in metadata.items() if v is not None})
    return {
        "name": llm_run_name(stage),
        "metadata": meta,
        "tags": ["llm", provider, model, f"stage:{stage_tag}"],
    }


def classify_llm_error(exc: BaseException) -> str:
    """Map a provider exception to a short, filterable error class."""
    text = f"{type(exc).__name__} {exc}".lower()
    raw_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    try:
        code = int(raw_code)
    except (TypeError, ValueError):
        code = None
    if code == 429 or any(s in text for s in ("429", "resource_exhausted", "rate limit", "quota")):
        return "429_rate_limit"
    if code == 503 or any(s in text for s in ("503", "unavailable", "overloaded", "high demand")):
        return "503_unavailable"
    if code in (408, 504) or any(s in text for s in ("timeout", "timed out", "deadline")):
        return "timeout"
    if code == 401 or any(s in text for s in ("401", "unauthorized", "invalid api key", "api key not valid")):
        return "401_auth"
    if code == 400 or "400" in text:
        return "400_bad_request"
    return type(exc).__name__ or "unknown"


def llm_error_metadata(stage: str, exc: BaseException) -> dict:
    """Metadata to attach to the surrounding span when an LLM call fails."""
    return {
        "error_class": classify_llm_error(exc),
        "error_stage": stage,
        "error_message": str(exc)[:300],
    }


def _build_provider_client(provider: str):
    """Construct the raw (LangSmith-wrapped) client for one provider."""
    if provider == "gemini":
        api_key = get_gemini_api_key()
        if not api_key:
            raise RuntimeError(
                "Gemini API key is not configured. Set LLM_PROVIDER=gemini and "
                "GEMINI_API_KEY in backend/.env (get a free key at "
                "https://aistudio.google.com/apikey)."
            )
        from google import genai
        from app.core.gemini_adapter import GeminiMessagesClient

        raw_client = genai.Client(api_key=api_key)
        # Wraps generate_content with LangSmith's Gemini wrapper (no-op when
        # tracing is disabled or langsmith is not installed).
        traced_client = wrap_llm_client(raw_client, provider="gemini")
        return GeminiMessagesClient(traced_client)

    if provider == "bedrock":
        from anthropic import AnthropicBedrock

        client = AnthropicBedrock(
            aws_access_key=settings.AWS_ACCESS_KEY_ID,
            aws_secret_key=settings.AWS_SECRET_ACCESS_KEY,
            aws_region=settings.AWS_REGION,
        )
    else:
        from anthropic import Anthropic

        client = Anthropic(api_key=settings.ANTHROPIC_API_KEY)

    # Wraps the client so every messages.create() call is traced in LangSmith
    # (no-op when tracing is disabled or langsmith is not installed).
    return wrap_llm_client(client, provider="anthropic")


def get_llm_client():
    """Return the reliable client wrapper (fallback, cache, validation, limits)."""
    provider = get_llm_provider()
    primary = _build_provider_client(provider)
    fallbacks: list[tuple[str, str, Any]] = []
    if (
        provider == "gemini"
        and bool(getattr(settings, "LLM_FALLBACK_ENABLED", True))
        and (getattr(settings, "ANTHROPIC_API_KEY", "") or "").strip()
    ):
        try:
            fallbacks.append((
                "anthropic",
                _model_for_provider("anthropic"),
                _build_provider_client("anthropic"),
            ))
        except Exception:
            fallbacks = []

    from app.core.llm_reliability import ReliableLLMClient

    return ReliableLLMClient(
        provider,
        primary,
        model=_model_for_provider(provider),
        fallbacks=fallbacks,
    )


# Backwards-compatible alias for any external imports.
get_claude_client = get_llm_client
