"""Self-eval tests for the LLM reliability layer.

Run from backend/:
    .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""

import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

from pydantic import ValidationError

from app.core import llm
from app.core.config import settings
from app.core.llm_reliability import (
    CleaningPlan,
    ColumnDecisionMap,
    DqExplanation,
    LLMBudgetExceeded,
    LLMRateLimitError,
    LLMValidationError,
    ReliableLLMClient,
    get_llm_stats,
    reset_llm_reliability_state,
    validate_reply_text,
)


def _response(text: str, input_tokens: int = 100, output_tokens: int = 20):
    return SimpleNamespace(
        content=[SimpleNamespace(text=text)],
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
    )


class _FakeMessages:
    def __init__(self, texts=None, error=None):
        self.texts = list(texts or ["ok"])
        self.error = error
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        index = min(len(self.calls) - 1, len(self.texts) - 1)
        return _response(self.texts[index])


class _FakeClient:
    def __init__(self, texts=None, error=None):
        self.messages = _FakeMessages(texts=texts, error=error)


def _extra(stage: str = "unit test") -> dict:
    return {"name": f"Test: {stage}", "metadata": {"stage": stage}}


class LLMReliabilityTests(unittest.TestCase):
    def setUp(self):
        reset_llm_reliability_state()

    def tearDown(self):
        reset_llm_reliability_state()

    def test_gemini_failure_falls_back_to_claude_and_tracks_stats(self):
        primary = _FakeClient(error=RuntimeError("503 Service Unavailable: high demand"))
        fallback = _FakeClient(["Claude fallback answer"])
        client = ReliableLLMClient(
            "gemini", primary, model="gemini-3.5-flash-lite",
            fallbacks=[("anthropic", "claude-haiku-4-5-20251001", fallback)],
        )
        response = client.messages.create(
            model="gemini-3.5-flash-lite", max_tokens=200,
            messages=[{"role": "user", "content": "hello"}],
            langsmith_extra=_extra("fallback stage"),
        )
        self.assertEqual(response.text, "Claude fallback answer")
        self.assertEqual(response.content[0].text, "Claude fallback answer")
        self.assertEqual(response.provider, "anthropic")
        self.assertEqual(response.model, "claude-haiku-4-5-20251001")
        self.assertTrue(response.fallback_used)
        self.assertFalse(response.cached)
        self.assertEqual(len(primary.messages.calls), 1)
        self.assertEqual(len(fallback.messages.calls), 1)
        self.assertEqual(fallback.messages.calls[0]["model"], "claude-haiku-4-5-20251001")
        self.assertTrue(fallback.messages.calls[0]["langsmith_extra"]["metadata"]["fallback_used"])
        self.assertNotIn("response_schema", fallback.messages.calls[0])

        stats = get_llm_stats()
        self.assertEqual(stats["requests"], 1)
        self.assertEqual(stats["provider_calls"], 2)
        self.assertEqual(stats["fallbacks"], 1)
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["error_rate"], 0.5)
        self.assertEqual(stats["input_tokens"], 100)
        self.assertEqual(stats["output_tokens"], 20)
        self.assertEqual(stats["total_tokens"], 120)
        self.assertGreater(stats["cost_usd"], 0)
        self.assertEqual(stats["errors_by_class"], {"503_unavailable": 1})
        self.assertEqual(stats["by_provider"]["gemini"]["errors"], 1)
        self.assertEqual(stats["by_provider"]["anthropic"]["calls"], 1)
        stage = stats["by_stage"]["fallback stage"]
        self.assertEqual(stage["requests"], 1)
        self.assertEqual(stage["provider_calls"], 2)
        self.assertEqual(stage["fallbacks"], 1)
        self.assertEqual(stage["errors"], 1)
        self.assertEqual(stage["input_tokens"], 100)
        self.assertEqual(stage["output_tokens"], 20)
        self.assertGreater(stage["cost_usd"], 0)
        self.assertGreaterEqual(stage["avg_latency_ms"], 0)

    def test_response_cache_avoids_duplicate_provider_calls(self):
        primary = _FakeClient(["cached answer"])
        client = ReliableLLMClient("gemini", primary, model="gemini-3.5-flash-lite")
        kwargs = dict(
            model="gemini-3.5-flash-lite",
            max_tokens=100,
            messages=[{"role": "user", "content": "same prompt"}],
            langsmith_extra=_extra("cache stage"),
        )
        first = client.messages.create(**kwargs)
        second = client.messages.create(**kwargs)
        self.assertEqual(first.text, "cached answer")
        self.assertFalse(first.cached)
        self.assertTrue(second.cached)
        self.assertEqual(second.text, "cached answer")
        self.assertEqual(second.provider, "gemini")
        self.assertEqual(len(primary.messages.calls), 1)

        different = dict(kwargs, messages=[{"role": "user", "content": "different prompt"}])
        third = client.messages.create(**different)
        self.assertFalse(third.cached)
        self.assertEqual(len(primary.messages.calls), 2)

        stats = get_llm_stats()
        self.assertEqual(stats["requests"], 3)
        self.assertEqual(stats["provider_calls"], 2)
        self.assertEqual(stats["cache_hits"], 1)
        self.assertEqual(stats["cache_misses"], 2)
        self.assertEqual(stats["cache_entries"], 2)
        self.assertEqual(stats["cache_hit_rate"], round(1 / 3, 4))
        self.assertEqual(stats["total_tokens"], 240)
        self.assertEqual(stats["by_stage"]["cache stage"]["cache_hits"], 1)

        with patch.object(settings, "LLM_CACHE_ENABLED", False):
            fourth = client.messages.create(**kwargs)
        self.assertFalse(fourth.cached)
        self.assertEqual(len(primary.messages.calls), 3)

    def test_strict_schema_validation_fallback_and_failure(self):
        valid_dq = (
            '{"summary": "Two tables have one orphan order.", '
            '"table_notes": {"orders": "One orphan customer_id."}, '
            '"priority_fixes": ["Map the orphan customer_id."], "caveats": []}'
        )
        primary = _FakeClient(['{"summary": "missing fields"}'])
        fallback = _FakeClient([valid_dq])
        client = ReliableLLMClient(
            "gemini", primary, model="gemini-model",
            fallbacks=[("anthropic", "claude-model", fallback)],
        )
        response = client.messages.create(
            model="gemini-model", max_tokens=300,
            messages=[{"role": "user", "content": "explain"}],
            langsmith_extra=_extra("schema stage"),
            response_schema=DqExplanation,
        )
        self.assertEqual(response.text, valid_dq)
        self.assertTrue(response.fallback_used)
        self.assertEqual(response.provider, "anthropic")
        self.assertEqual(len(primary.messages.calls), 1)
        self.assertEqual(len(fallback.messages.calls), 1)
        self.assertNotIn("response_schema", primary.messages.calls[0])
        stats = get_llm_stats()
        self.assertEqual(stats["errors_by_class"], {"validation_error": 1})
        self.assertEqual(stats["by_stage"]["schema stage"]["fallbacks"], 1)

        # Both providers returning schema-invalid replies must raise, not leak text.
        reset_llm_reliability_state()
        bad_client = ReliableLLMClient(
            "gemini", _FakeClient(["not json"]), model="gemini-model",
            fallbacks=[("anthropic", "claude-model", _FakeClient(["still not json"]))],
        )
        with self.assertRaises(LLMValidationError) as ctx:
            bad_client.messages.create(
                model="gemini-model", max_tokens=100,
                messages=[{"role": "user", "content": "explain"}],
                response_schema=DqExplanation,
            )
        self.assertIn("DqExplanation", str(ctx.exception))
        invalid_stats = get_llm_stats()
        self.assertEqual(invalid_stats["errors"], 2)
        self.assertEqual(invalid_stats["errors_by_class"]["validation_error"], 2)
        self.assertEqual(invalid_stats["provider_calls"], 2)
        self.assertEqual(invalid_stats["cache_entries"], 0)

        # Prose replies are validated too: empty output fails and triggers fallback.
        reset_llm_reliability_state()
        prose_client = ReliableLLMClient(
            "gemini", _FakeClient(["   "]), model="gemini-model",
            fallbacks=[("anthropic", "claude-model", _FakeClient(["usable prose"]))],
        )
        prose = prose_client.messages.create(
            model="gemini-model", max_tokens=100,
            messages=[{"role": "user", "content": "chat"}],
        )
        self.assertEqual(prose.text, "usable prose")
        self.assertTrue(prose.fallback_used)

        # Schema helper checks cover all structured shapes.
        validate_reply_text(valid_dq, DqExplanation)
        validate_reply_text('[{"action": "drop_duplicates", "reason": "exact duplicates"}]', CleaningPlan)
        validate_reply_text('{"age": {"action": "cap", "reason": "sentinel"}}', ColumnDecisionMap)
        with self.assertRaises(ValueError):
            validate_reply_text("   ")
        with self.assertRaises(ValidationError):
            validate_reply_text('{"age": "not-an-object"}', ColumnDecisionMap)
        with self.assertRaises(ValidationError):
            validate_reply_text('{"not": "a list"}', CleaningPlan)

    def test_rate_limit_and_daily_budget_guards(self):
        client = ReliableLLMClient("gemini", _FakeClient(["ok"]), model="gemini-model")
        with patch.object(settings, "LLM_RATE_LIMIT_PER_MINUTE", 2):
            for index in range(2):
                response = client.messages.create(
                    model="gemini-model", max_tokens=50,
                    messages=[{"role": "user", "content": f"prompt {index}"}],
                    use_cache=False,
                )
                self.assertEqual(response.text, "ok")
            with self.assertRaises(LLMRateLimitError):
                client.messages.create(
                    model="gemini-model", max_tokens=50,
                    messages=[{"role": "user", "content": "prompt 3"}],
                    use_cache=False,
                )
        stats = get_llm_stats()
        self.assertEqual(stats["rate_limited"], 1)
        self.assertEqual(stats["provider_calls"], 2)
        self.assertGreaterEqual(stats["rate_limit_remaining"], 0)

        reset_llm_reliability_state()
        expensive = ReliableLLMClient(
            "gemini", _FakeClient(["costly"]), model="gemini-model"
        )
        with patch.object(settings, "LLM_DAILY_BUDGET_USD", 0.000001):
            first = expensive.messages.create(
                model="gemini-model", max_tokens=50,
                messages=[{"role": "user", "content": "budget 1"}],
                use_cache=False,
            )
            self.assertEqual(first.text, "costly")
            with self.assertRaises(LLMBudgetExceeded):
                expensive.messages.create(
                    model="gemini-model", max_tokens=50,
                    messages=[{"role": "user", "content": "budget 2"}],
                    use_cache=False,
                )
        stats = get_llm_stats()
        self.assertEqual(stats["budget_exceeded"], 1)
        self.assertEqual(stats["provider_calls"], 1)
        self.assertGreater(stats["daily_cost_usd"], 0.000001)

    def test_get_llm_client_wires_reliability_and_gemini_fallback(self):
        primary = _FakeClient(["primary"])
        fallback = _FakeClient(["fallback"])
        built = []

        def fake_build(provider):
            built.append(provider)
            return primary if provider == "gemini" else fallback

        with (
            patch.object(settings, "LLM_PROVIDER", "gemini"),
            patch.object(settings, "GEMINI_API_KEY", "test-gemini-key"),
            patch.object(settings, "ANTHROPIC_API_KEY", "test-anthropic-key"),
            patch.object(settings, "LLM_FALLBACK_ENABLED", True),
            patch.object(llm, "_build_provider_client", side_effect=fake_build),
        ):
            client = llm.get_llm_client()
        self.assertIsInstance(client, ReliableLLMClient)
        self.assertEqual(client.provider, "gemini")
        self.assertEqual(built, ["gemini", "anthropic"])
        self.assertEqual(len(client.fallbacks), 1)
        self.assertEqual(client.fallbacks[0][0], "anthropic")
        self.assertEqual(client.fallbacks[0][2], fallback)

        built.clear()
        with (
            patch.object(settings, "LLM_PROVIDER", "gemini"),
            patch.object(settings, "GEMINI_API_KEY", "test-gemini-key"),
            patch.object(settings, "ANTHROPIC_API_KEY", ""),
            patch.object(settings, "LLM_FALLBACK_ENABLED", True),
            patch.object(llm, "_build_provider_client", side_effect=fake_build),
        ):
            no_fallback = llm.get_llm_client()
        self.assertEqual(no_fallback.fallbacks, [])
        self.assertEqual(built, ["gemini"])

        built.clear()
        with (
            patch.object(settings, "LLM_PROVIDER", "gemini"),
            patch.object(settings, "GEMINI_API_KEY", "test-gemini-key"),
            patch.object(settings, "ANTHROPIC_API_KEY", "test-anthropic-key"),
            patch.object(settings, "LLM_FALLBACK_ENABLED", False),
            patch.object(llm, "_build_provider_client", side_effect=fake_build),
        ):
            disabled = llm.get_llm_client()
        self.assertEqual(disabled.fallbacks, [])
        self.assertEqual(built, ["gemini"])


if __name__ == "__main__":
    unittest.main(verbosity=2)