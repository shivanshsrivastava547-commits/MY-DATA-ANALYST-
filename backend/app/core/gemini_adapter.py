"""Anthropic-style adapter for Google AI Studio / Gemini API.

The rest of the backend talks to the LLM through a small Anthropic-shaped
surface::

    client = get_llm_client()
    resp = client.messages.create(
        model=get_llm_model(),
        max_tokens=500,
        system="...",            # optional
        messages=[{"role": "user", "content": "..."}],
        langsmith_extra={"name": "..."},
    )
    text = resp.content[0].text

``GeminiMessagesClient`` bridges that surface to the official ``google-genai``
SDK (``client.models.generate_content``) so all agents keep working unchanged
when ``LLM_PROVIDER=gemini``. LangSmith tracing is handled by the caller via
``wrap_gemini`` - this adapter only forwards ``langsmith_extra`` when the
underlying ``generate_content`` method is wrapped.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from app.core.llm import classify_llm_error

# Gemini counts thinking tokens toward max_output_tokens. Flash-Lite defaults to
# minimal thinking, but a little headroom avoids truncated / empty answers when
# call sites ask for 500-1000 output tokens.
_THINKING_TOKEN_HEADROOM = 512
# Transient provider errors (429 quota / 503 high demand) are retried with
# exponential backoff before handing the failure back to the caller.
_MAX_ATTEMPTS = 3
_RETRY_BASE_DELAY_S = 1.5
_RETRYABLE_ERRORS = {"429_rate_limit", "503_unavailable"}


@dataclass
class _TextBlock:
    text: str
    type: str = "text"


class GeminiResponse:
    """Minimal Anthropic-like response exposing ``content[0].text``."""

    def __init__(self, text: str, raw_response: Any):
        self.content = [_TextBlock(text=text)]
        self.text = text
        self.raw_response = raw_response
        usage = getattr(raw_response, "usage_metadata", None)
        self.usage = SimpleNamespace(
            input_tokens=int(getattr(usage, "prompt_token_count", 0) or 0),
            output_tokens=int(getattr(usage, "candidates_token_count", 0) or 0),
        )


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str) and block.get("type", "text") == "text":
                    parts.append(text)
            else:
                text = getattr(block, "text", None)
                if isinstance(text, str) and getattr(block, "type", "text") == "text":
                    parts.append(text)
        return "\n".join(p for p in parts if p)
    return str(content)


def _build_contents(messages: list[dict[str, Any]], system: Any, types: Any) -> tuple[list[Any], str]:
    """Translate Anthropic-style messages into Gemini ``contents``."""
    system_parts: list[str] = []
    if system:
        system_text = _content_to_text(system).strip()
        if system_text:
            system_parts.append(system_text)

    turns: list[list[str]] = []
    for message in messages or []:
        role = str(message.get("role", "user")).strip().lower()
        text = _content_to_text(message.get("content"))
        if not text.strip():
            continue
        if role == "system":
            system_parts.append(text)
            continue
        gemini_role = "model" if role in ("assistant", "model") else "user"
        # Gemini expects alternating turns; merge consecutive turns with the
        # same role instead of failing on chat histories that repeat a role.
        if turns and turns[-1][0] == gemini_role:
            turns[-1][1] = f"{turns[-1][1]}\n\n{text}"
        else:
            turns.append([gemini_role, text])

    if not turns:
        raise ValueError("Gemini request needs at least one non-empty message")
    if turns[0][0] == "model":
        turns.insert(0, ["user", "Continue the conversation."])

    contents = [
        types.Content(role=role, parts=[types.Part.from_text(text=text)])
        for role, text in turns
    ]
    return contents, "\n\n".join(system_parts)


def _extract_text(response: Any) -> str:
    """Join visible response text, skipping Gemini "thought" parts."""
    try:
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            content = getattr(candidates[0], "content", None)
            parts = getattr(content, "parts", None) or []
            texts: list[str] = []
            for part in parts:
                if getattr(part, "thought", False):
                    continue
                text = getattr(part, "text", None)
                if isinstance(text, str) and text:
                    texts.append(text)
            if texts:
                return "".join(texts)
    except Exception:
        pass
    try:
        text = response.text
        if isinstance(text, str):
            return text
    except Exception:
        pass
    return ""


def _empty_response_reason(response: Any) -> str:
    reasons: list[str] = []
    try:
        feedback = getattr(response, "prompt_feedback", None)
        block_reason = getattr(feedback, "block_reason", None)
        if block_reason:
            reasons.append(f"prompt blocked: {block_reason}")
    except Exception:
        pass
    try:
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            finish_reason = getattr(candidates[0], "finish_reason", None)
            if finish_reason:
                reasons.append(f"finish reason: {finish_reason}")
    except Exception:
        pass
    return ", ".join(reasons)


def _generate_with_retry(generate_content: Any, generate_kwargs: dict[str, Any], langsmith_extra: Any) -> Any:
    """Call Gemini with retry/backoff for transient 429/503 responses."""
    # ``wrap_gemini`` (LangSmith) uses functools.wraps, so a wrapped method
    # exposes ``__wrapped__`` and accepts ``langsmith_extra``.
    wrapped = langsmith_extra is not None and hasattr(generate_content, "__wrapped__")
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        kwargs = dict(generate_kwargs)
        if wrapped:
            extra = dict(langsmith_extra)
            extra["metadata"] = {**(extra.get("metadata") or {}), "attempt": attempt}
            kwargs["langsmith_extra"] = extra
        try:
            return generate_content(**kwargs)
        except Exception as exc:
            error_class = classify_llm_error(exc)
            if attempt == _MAX_ATTEMPTS or error_class not in _RETRYABLE_ERRORS:
                raise
            delay = _RETRY_BASE_DELAY_S * (2 ** (attempt - 1))
            print(
                f"Gemini call failed transiently ({error_class}); retrying in "
                f"{delay:.1f}s (attempt {attempt + 1}/{_MAX_ATTEMPTS})"
            )
            time.sleep(delay)


class _GeminiMessages:
    def __init__(self, client: Any):
        self._client = client

    def create(
        self,
        *,
        model: str,
        max_tokens: int = 1024,
        system: Any = None,
        messages: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> GeminiResponse:
        from google.genai import types

        langsmith_extra = kwargs.pop("langsmith_extra", None)
        temperature = kwargs.pop("temperature", None)
        if kwargs:
            unexpected = ", ".join(sorted(kwargs))
            raise TypeError(f"Unsupported argument(s) for Gemini adapter: {unexpected}")

        contents, system_instruction = _build_contents(messages or [], system, types)

        # A plain dict is a valid GenerateContentConfigDict for google-genai and
        # survives LangSmith's tracing wrapper untouched.
        config: dict[str, Any] = {
            "system_instruction": system_instruction or None,
            "max_output_tokens": int(max_tokens) + _THINKING_TOKEN_HEADROOM,
        }
        if temperature is not None:
            config["temperature"] = float(temperature)

        generate_kwargs: dict[str, Any] = {
            "model": model,
            "contents": contents,
            "config": config,
        }
        response = _generate_with_retry(
            self._client.models.generate_content, generate_kwargs, langsmith_extra
        )
        text = _extract_text(response)
        if not text:
            reason = _empty_response_reason(response)
            suffix = f" ({reason})" if reason else ""
            raise RuntimeError(f"Gemini returned no text{suffix}")
        return GeminiResponse(text, response)


class GeminiMessagesClient:
    """Exposes ``client.messages.create(...)`` over a ``google-genai`` client."""

    def __init__(self, client: Any):
        self._client = client
        self.messages = _GeminiMessages(client)

    def __getattr__(self, item: str) -> Any:
        return getattr(self._client, item)
