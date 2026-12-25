"""Phase 4 tests: schema validation, streaming buffer, context builder, budgets, retries, cancel."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from reflex.config import load_dotenv
from reflex.contracts import ActionProposal, ActionType, IntentSource, Region
from reflex.inference import (
    ActionSchemaError,
    AnthropicMessagesAdapter,
    BudgetExceededError,
    ContextBuilder,
    GeminiAdapter,
    InferenceEngine,
    InferenceEngineConfig,
    MockModelAdapter,
    ModelError,
    ModelRateLimitError,
    ModelTimeoutError,
    OllamaAdapter,
    StreamingActionBuffer,
    parse_action_json,
)
from reflex.perception import FakeScreenSource
from reflex.runtime import CancellationTokenSource, EventBus, SharedRuntimeState
from reflex.telemetry import MetricsCollector


class TestInferenceSchemaAndContext(unittest.TestCase):
    def test_streaming_buffer_never_emits_partial_json(self) -> None:
        buf = StreamingActionBuffer()
        buf.append('{"action": "click", ')
        self.assertIsNone(buf.try_parse(request_id="r1", screen_revision=1, intent_revision=1))
        buf.append('"x": 100, "y": 200, ')
        self.assertIsNone(buf.try_parse(request_id="r1", screen_revision=1, intent_revision=1))
        buf.append('"target_description": "Open button"}')
        proposal = buf.try_parse(request_id="r1", screen_revision=1, intent_revision=1)
        self.assertIsNotNone(proposal)
        self.assertEqual(proposal.action, ActionType.CLICK)  # type: ignore[union-attr]

    def test_malformed_and_unknown_fields_rejected(self) -> None:
        with self.assertRaises(ActionSchemaError):
            parse_action_json("not json", request_id="r", default_screen_revision=1, default_intent_revision=1)
        with self.assertRaises(ActionSchemaError):
            parse_action_json(
                json.dumps({"action": "shell_exec", "target_description": "hack"}),
                request_id="r",
                default_screen_revision=1,
                default_intent_revision=1,
            )
        with self.assertRaises(ActionSchemaError):
            parse_action_json(
                json.dumps({"action": "click", "x": 10, "y": 20, "target_description": "btn", "approve": True}),
                request_id="r",
                default_screen_revision=1,
                default_intent_revision=1,
            )

    def test_context_builder_supports_crop_and_untrusted_boundary(self) -> None:
        source = FakeScreenSource(width=160, height=90)
        state = SharedRuntimeState()
        intent, _, _ = state.bump_intent(source=IntentSource.TYPED, text="click ok", is_final=True)
        frame = source.capture(1)
        ctx = ContextBuilder().build(
            frame=frame,
            intent=intent,
            relevant_region=Region(x=10, y=10, width=50, height=30),
        )
        self.assertEqual(ctx.image.width, 50)  # type: ignore[union-attr]
        self.assertEqual(ctx.image.height, 30)  # type: ignore[union-attr]
        self.assertIn("UNTRUSTED", ctx.system_instructions)
        self.assertIn("UNTRUSTED_SCREEN_CONTENT", ctx.to_prompt_payload()["untrusted_data_notice"])

    def test_anthropic_adapter_builds_prompt_cache_payload_and_requires_env_key(self) -> None:
        source = FakeScreenSource(width=32, height=24)
        state = SharedRuntimeState()
        intent, _, _ = state.bump_intent(source=IntentSource.TYPED, text="wait", is_final=True)
        ctx = ContextBuilder().build(frame=source.capture(1), intent=intent)
        adapter = AnthropicMessagesAdapter(enable_prompt_caching=True, api_key_env="MISSING_REFLEX_KEY_TEST")
        body = adapter.build_request_body(ctx)
        self.assertEqual(body["system"][0]["cache_control"], {"type": "ephemeral"})  # type: ignore[index]
        with self.assertRaises(ModelError):
            asyncio.run(
                adapter.propose_action(ctx, "req-1", CancellationTokenSource("req-1").token)
            )

    def test_gemini_adapter_request_response_usage_and_429(self) -> None:
        source = FakeScreenSource(width=32, height=24)
        state = SharedRuntimeState()
        intent, _, _ = state.bump_intent(source=IntentSource.TYPED, text="open folder", is_final=True)
        ctx = ContextBuilder().build(frame=source.capture(1), intent=intent)
        adapter = GeminiAdapter(model_id="gemini-2.5-flash", api_key_env="TEST_REFLEX_GEMINI_KEY")
        self.assertIn("gemini-2.5-flash:generateContent", adapter.endpoint_url)
        self.assertNotIn("key=", adapter.endpoint_url)

        body = adapter.build_request_body(ctx)
        self.assertIn("system_instruction", body)
        self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")  # type: ignore[index]
        parts = body["contents"][0]["parts"]  # type: ignore[index]
        self.assertEqual(parts[1]["inline_data"]["mime_type"], "image/png")

        # Missing env key raises ModelError
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TEST_REFLEX_GEMINI_KEY", None)
            with self.assertRaises(ModelError):
                asyncio.run(
                    adapter.propose_action(ctx, "req-g1", CancellationTokenSource("req-g1").token)
                )

        # Valid mocked REST response parses proposal + usageMetadata
        fake_response = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "action": "click",
                                        "x": 12,
                                        "y": 14,
                                        "target_description": "Open folder",
                                        "risk": "low",
                                    }
                                )
                            }
                        ]
                    }
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 180,
                "candidatesTokenCount": 24,
                "cachedContentTokenCount": 60,
            },
        }
        with mock.patch.dict(os.environ, {"TEST_REFLEX_GEMINI_KEY": "fake-key-for-unit-test"}):
            with mock.patch.object(adapter, "_post_json", return_value=fake_response):
                resp = asyncio.run(
                    adapter.propose_action(ctx, "req-g2", CancellationTokenSource("req-g2").token)
                )
        self.assertEqual(resp.provider, "gemini")
        self.assertIsNotNone(resp.proposal)
        self.assertEqual(resp.proposal.action, ActionType.CLICK)  # type: ignore[union-attr]
        self.assertEqual(resp.usage.tokens_input, 180)
        self.assertEqual(resp.usage.tokens_output, 24)
        self.assertEqual(resp.usage.cache_read_tokens, 60)
        self.assertEqual(resp.usage.estimated_cost_usd, 0.0)
        self.assertTrue(resp.cache_hit)

        # HTTP 429 maps to ModelRateLimitError
        http_429 = urllib.error.HTTPError(
            adapter.endpoint_url, 429, "Too Many Requests", {}, None  # type: ignore[arg-type]
        )
        with mock.patch("urllib.request.urlopen", side_effect=http_429):
            with self.assertRaises(ModelRateLimitError):
                adapter._post_json(body, "fake-key-for-unit-test")

    def test_ollama_adapter_request_response_and_unreachable(self) -> None:
        source = FakeScreenSource(width=32, height=24)
        state = SharedRuntimeState()
        intent, _, _ = state.bump_intent(source=IntentSource.TYPED, text="open folder", is_final=True)
        ctx = ContextBuilder().build(frame=source.capture(1), intent=intent)
        adapter = OllamaAdapter(model_id="qwen3-vl:8b", base_url="http://localhost:11434")
        self.assertEqual(adapter.endpoint_url, "http://localhost:11434/api/chat")

        body = adapter.build_request_body(ctx)
        self.assertEqual(body["model"], "qwen3-vl:8b")
        self.assertNotIn("format", body)
        self.assertFalse(body["stream"])
        self.assertEqual(len(body["messages"][1]["images"]), 1)  # type: ignore[index]

        fake_resp = {
            "message": {
                "content": json.dumps(
                    {
                        "action": "click",
                        "x": 10,
                        "y": 12,
                        "target_description": "Open folder",
                    }
                )
            },
            "prompt_eval_count": 120,
            "eval_count": 18,
        }
        with mock.patch.object(adapter, "_post_json", return_value=fake_resp):
            resp = asyncio.run(
                adapter.propose_action(ctx, "req-o1", CancellationTokenSource("req-o1").token)
            )
        self.assertEqual(resp.provider, "ollama")
        self.assertEqual(resp.proposal.action, ActionType.CLICK)  # type: ignore[union-attr]
        self.assertEqual(resp.usage.tokens_input, 120)
        self.assertEqual(resp.usage.tokens_output, 18)
        self.assertEqual(resp.usage.estimated_cost_usd, 0.0)

        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("Connection refused")):
            with self.assertRaises(ModelError):
                adapter._post_json(body)

    def test_ollama_adapter_scales_qwen3_vl_normalized_coords_to_display_geometry(self) -> None:
        source = FakeScreenSource(width=1512, height=982)
        state = SharedRuntimeState()
        intent, _, _ = state.bump_intent(source=IntentSource.TYPED, text="click open demo", is_final=True)
        frame = source.capture(1)
        ctx = ContextBuilder().build(frame=frame, intent=intent)

        # Auto-enabled [0, 1000] scaling for qwen3-vl
        qwen = OllamaAdapter(model_id="qwen3-vl:8b-instruct", base_url="http://localhost:11434")
        self.assertEqual(qwen.coordinate_scale, 1000.0)
        fake_resp = {
            "message": {
                "content": json.dumps(
                    {
                        "action": "click",
                        "x": 497,
                        "y": 588,
                        "target_description": "OPEN DEMO",
                    }
                )
            },
            "prompt_eval_count": 100,
            "eval_count": 20,
        }
        with mock.patch.object(qwen, "_post_json", return_value=fake_resp):
            resp = asyncio.run(
                qwen.propose_action(ctx, "req-q1", CancellationTokenSource("req-q1").token)
            )
        self.assertEqual(resp.proposal.x, 751)  # type: ignore[union-attr]
        self.assertEqual(resp.proposal.y, 577)  # type: ignore[union-attr]

        # Crop region mapping
        crop_ctx = ContextBuilder().build(frame=frame, intent=intent, relevant_region=Region(100, 200, 400, 300))
        with mock.patch.object(
            qwen,
            "_post_json",
            return_value={
                "message": {"content": json.dumps({"action": "click", "x": 500, "y": 500, "target_description": "Center"})}
            },
        ):
            crop_resp = asyncio.run(
                qwen.propose_action(crop_ctx, "req-q2", CancellationTokenSource("req-q2").token)
            )
        self.assertEqual(crop_resp.proposal.x, 300)  # type: ignore[union-attr]
        self.assertEqual(crop_resp.proposal.y, 350)  # type: ignore[union-attr]

        # Explicit opt-out or non-Qwen model leaves pixel coordinates unchanged
        pixel_adapter = OllamaAdapter(model_id="llava:latest", base_url="http://localhost:11434")
        self.assertEqual(pixel_adapter.coordinate_scale, 0.0)
        with mock.patch.object(pixel_adapter, "_post_json", return_value=fake_resp):
            raw_resp = asyncio.run(
                pixel_adapter.propose_action(ctx, "req-q3", CancellationTokenSource("req-q3").token)
            )
        self.assertEqual(raw_resp.proposal.x, 497)  # type: ignore[union-attr]
        self.assertEqual(raw_resp.proposal.y, 588)  # type: ignore[union-attr]

    def test_load_dotenv_preserves_existing_env(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as tmp:
            tmp.write('# comment\nTEST_DOTENV_A="hello"\nTEST_DOTENV_B=from_file\n')
            env_path = Path(tmp.name)
        try:
            with mock.patch.dict(os.environ, {"TEST_DOTENV_B": "from_env"}, clear=False):
                os.environ.pop("TEST_DOTENV_A", None)
                loaded = load_dotenv(env_path)
                self.assertEqual(loaded, 1)
                self.assertEqual(os.environ["TEST_DOTENV_A"], "hello")
                self.assertEqual(os.environ["TEST_DOTENV_B"], "from_env")
        finally:
            env_path.unlink(missing_ok=True)


class TestInferenceEngine(unittest.TestCase):
    def _build_engine(
        self, adapter: MockModelAdapter, config: InferenceEngineConfig | None = None
    ):
        state = SharedRuntimeState()
        intent, _, _ = state.bump_intent(source=IntentSource.TYPED, text="open folder", is_final=True)
        frame = FakeScreenSource(width=64, height=36).capture(1)
        ctx = ContextBuilder().build(frame=frame, intent=intent)
        metrics = MetricsCollector(simulated=True)
        bus = EventBus(simulated=True)
        engine = InferenceEngine(
            adapter,
            shared_state=state,
            event_bus=bus,
            metrics=metrics,
            config=config or InferenceEngineConfig(max_rps=10.0, timeout_seconds=0.5, max_retries=1),
        )
        return engine, ctx, state, metrics

    def test_cancelled_request_records_usage_and_discards_proposal(self) -> None:
        adapter = MockModelAdapter(simulated_latency_ms=30.0, cost_per_call_usd=0.01)
        engine, ctx, state, metrics = self._build_engine(adapter)
        cts = CancellationTokenSource("req-cancel", intent_revision=ctx.intent_revision)

        async def scenario():
            task = asyncio.create_task(engine.request_action(ctx, cts))
            await asyncio.sleep(0.01)
            cts.cancel("user_interrupted")
            return await task

        result = asyncio.run(scenario())
        self.assertIsNone(result)
        self.assertGreater(state.spent_task_usd, 0.0)
        self.assertEqual(metrics.snapshot()["counters"]["stale_proposals_rejected"], 1)

    def test_timeout_and_retry_on_provider_error(self) -> None:
        slow = MockModelAdapter(simulated_latency_ms=200.0)
        engine, ctx, _, _ = self._build_engine(
            slow, InferenceEngineConfig(max_rps=10.0, timeout_seconds=0.03, max_retries=0)
        )
        with self.assertRaises(ModelTimeoutError):
            asyncio.run(engine.request_action(ctx))

        flaky = MockModelAdapter(
            scripted_responses=[
                ModelError("transient 503"),
                ['{"action": "wait", ', '"target_description": "recovered"}'],
            ]
        )
        engine2, ctx2, _, _ = self._build_engine(
            flaky, InferenceEngineConfig(max_rps=10.0, timeout_seconds=1.0, max_retries=1, retry_backoff_seconds=0.01)
        )
        proposal = asyncio.run(engine2.request_action(ctx2))
        self.assertIsNotNone(proposal)
        self.assertEqual(proposal.target_description, "recovered")  # type: ignore[union-attr]

    def test_out_of_order_response_rejected(self) -> None:
        stale_proposal = ActionProposal("old", ActionType.CLICK, 1, 1, "old button", x=5, y=5)
        adapter = MockModelAdapter(scripted_responses=[stale_proposal])
        engine, ctx, state, metrics = self._build_engine(adapter)
        state.bump_intent(source=IntentSource.VOICE, text="new instruction", is_final=True)
        result = asyncio.run(engine.request_action(ctx))
        self.assertIsNone(result)
        self.assertEqual(metrics.snapshot()["counters"]["stale_proposals_rejected"], 1)

    def test_rate_limit_and_budget_exhaustion(self) -> None:
        adapter = MockModelAdapter(cost_per_call_usd=0.60)
        engine, ctx, _, _ = self._build_engine(
            adapter, InferenceEngineConfig(max_rps=1.0, per_task_budget_usd=0.50, daily_budget_usd=5.0)
        )
        first = asyncio.run(engine.request_action(ctx))
        self.assertIsNotNone(first)
        with self.assertRaises(BudgetExceededError):
            asyncio.run(engine.request_action(ctx))

        adapter2 = MockModelAdapter(cost_per_call_usd=0.01)
        engine2, ctx2, _, _ = self._build_engine(
            adapter2, InferenceEngineConfig(max_rps=1.0, per_task_budget_usd=5.0)
        )
        asyncio.run(engine2.request_action(ctx2))
        with self.assertRaises(ModelRateLimitError):
            asyncio.run(engine2.request_action(ctx2))


if __name__ == "__main__":
    unittest.main()
