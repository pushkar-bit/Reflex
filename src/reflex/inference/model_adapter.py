"""Concrete model adapters (deterministic Mock + Anthropic API) and budgeted InferenceEngine."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import struct
import time
import urllib.error
import urllib.request
import uuid
import zlib
from collections import deque
from dataclasses import dataclass, replace
from typing import Callable, Deque, Optional, Sequence

from reflex.contracts.actions import ActionProposal, ActionType, AdvisoryRisk
from reflex.contracts.telemetry import EventCategory, EventSeverity
from reflex.contracts.time import monotonic_ns
from reflex.inference.action_schema import (
    ActionSchemaError,
    StreamingActionBuffer,
    parse_action_json,
)
from reflex.inference.base_adapter import (
    BudgetExceededError,
    ModelAdapter,
    ModelError,
    ModelRateLimitError,
    ModelResponse,
    ModelTimeoutError,
    ModelUsage,
)
from reflex.inference.context_builder import InferenceContext
from reflex.perception.images import RawImage
from reflex.runtime.cancellation import CancellationToken, CancellationTokenSource
from reflex.runtime.event_bus import EventBus
from reflex.runtime.shared_state import SharedRuntimeState
from reflex.telemetry.metrics import MetricsCollector


def _encode_png_rgb(image: RawImage) -> bytes:
    """Minimal stdlib PNG encoder for RGB images sent to multimodal APIs."""
    if image.channels == 4:
        rgb = bytearray()
        for i in range(0, len(image.data), 4):
            rgb.extend(image.data[i : i + 3])
        raw = bytes(rgb)
    elif image.channels == 1:
        rgb = bytearray()
        for b in image.data:
            rgb.extend((b, b, b))
        raw = bytes(rgb)
    else:
        raw = image.data

    stride = image.width * 3
    scanlines = bytearray()
    for y in range(image.height):
        scanlines.append(0)  # filter type 0
        scanlines.extend(raw[y * stride : (y + 1) * stride])

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", image.width, image.height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(scanlines)) + _chunk(b"IEND", b"")


class MockModelAdapter(ModelAdapter):
    """Deterministic test adapter supporting scripted outputs, streaming chunks, latency, and faults."""

    provider = "mock"
    supports_streaming = True
    supports_prompt_caching = True

    def __init__(
        self,
        model_id: str = "mock-deterministic-v1",
        *,
        simulated_latency_ms: float = 0.0,
        scripted_responses: Optional[Sequence[object]] = None,
        cost_per_call_usd: float = 0.001,
        tokens_input: int = 240,
        tokens_output: int = 36,
    ) -> None:
        self.model_id = model_id
        self.simulated_latency_ms = max(0.0, simulated_latency_ms)
        self._script: Deque[object] = deque(scripted_responses or ())
        self.cost_per_call_usd = cost_per_call_usd
        self.tokens_input = tokens_input
        self.tokens_output = tokens_output
        self.call_count = 0
        self.last_context: Optional[InferenceContext] = None
        self._prompt_cache: set[str] = set()

    def queue_response(self, item: object) -> None:
        """Queue an ActionProposal, JSON string, chunk list, or Exception."""
        self._script.append(item)

    async def propose_action(
        self,
        context: InferenceContext,
        request_id: str,
        cancellation_token: CancellationToken,
    ) -> ModelResponse:
        start_ns = monotonic_ns()
        self.call_count += 1
        self.last_context = context
        cache_hit = context.system_instructions in self._prompt_cache
        self._prompt_cache.add(context.system_instructions)

        if self.simulated_latency_ms > 0:
            await asyncio.sleep(self.simulated_latency_ms / 1000.0)

        usage = ModelUsage(
            tokens_input=self.tokens_input,
            tokens_output=self.tokens_output,
            cache_read_tokens=self.tokens_input // 2 if cache_hit else 0,
            estimated_cost_usd=self.cost_per_call_usd * (0.6 if cache_hit else 1.0),
            latency_ms=(monotonic_ns() - start_ns) / 1_000_000.0,
            cancelled=cancellation_token.is_cancelled,
        )

        if not self._script:
            proposal = ActionProposal(
                request_id=request_id,
                action=ActionType.WAIT,
                screen_revision=context.screen_revision,
                intent_revision=context.intent_revision,
                target_description="Default mock wait",
                advisory_risk=AdvisoryRisk.LOW,
                wait_ms=10,
            )
            return ModelResponse(
                request_id=request_id,
                proposal=proposal,
                usage=usage,
                provider=self.provider,
                model_id=self.model_id,
                cache_hit=cache_hit,
            )

        item = self._script.popleft()
        if isinstance(item, Exception):
            raise item

        if isinstance(item, ActionProposal):
            # Re-bind request_id if caller left it blank/generic
            bound = ActionProposal(
                request_id=request_id,
                action=item.action,
                screen_revision=item.screen_revision,
                intent_revision=item.intent_revision,
                target_description=item.target_description,
                advisory_risk=item.advisory_risk,
                x=item.x,
                y=item.y,
                element_ref=item.element_ref,
                text=item.text,
                key=item.key,
                keys=item.keys,
                scroll_dx=item.scroll_dx,
                scroll_dy=item.scroll_dy,
                wait_ms=item.wait_ms,
                target_window_id=item.target_window_id or context.frame_metadata.active_window_id,
                created_monotonic_ns=monotonic_ns(),
            )
            return ModelResponse(
                request_id=request_id,
                proposal=bound,
                usage=usage,
                provider=self.provider,
                model_id=self.model_id,
                cache_hit=cache_hit,
            )

        if isinstance(item, (list, tuple)):
            buf = StreamingActionBuffer()
            for chunk in item:
                buf.append(str(chunk))
            proposal = buf.finalize(
                request_id=request_id,
                screen_revision=context.screen_revision,
                intent_revision=context.intent_revision,
                default_window_id=context.frame_metadata.active_window_id,
            )
            return ModelResponse(
                request_id=request_id,
                proposal=proposal,
                usage=usage,
                provider=self.provider,
                model_id=self.model_id,
                raw_output=buf.current_text(),
                cache_hit=cache_hit,
            )

        raw = str(item)
        proposal = parse_action_json(
            raw,
            request_id=request_id,
            default_screen_revision=context.screen_revision,
            default_intent_revision=context.intent_revision,
            default_window_id=context.frame_metadata.active_window_id,
        )
        return ModelResponse(
            request_id=request_id,
            proposal=proposal,
            usage=usage,
            provider=self.provider,
            model_id=self.model_id,
            raw_output=raw,
            cache_hit=cache_hit,
        )


class AnthropicMessagesAdapter(ModelAdapter):
    """Real API-backed adapter for Anthropic Messages API (credentials from env only).

    Uses stdlib `urllib` so no third-party HTTP dependency is required.
    Supports prompt caching (`cache_control: ephemeral`) on static system instructions.
    """

    provider = "anthropic"
    supports_streaming = False
    supports_prompt_caching = True
    API_URL = "https://api.anthropic.com/v1/messages"
    API_VERSION = "2023-06-01"

    def __init__(
        self,
        model_id: str = "claude-3-5-sonnet-20241022",
        *,
        api_key_env: str = "ANTHROPIC_API_KEY",
        max_tokens: int = 256,
        input_cost_per_mtok: float = 3.0,
        output_cost_per_mtok: float = 15.0,
        enable_prompt_caching: bool = True,
        timeout_seconds: float = 15.0,
    ) -> None:
        self.model_id = model_id
        self.api_key_env = api_key_env
        self.max_tokens = max_tokens
        self.input_cost_per_mtok = input_cost_per_mtok
        self.output_cost_per_mtok = output_cost_per_mtok
        self.enable_prompt_caching = enable_prompt_caching
        self.timeout_seconds = timeout_seconds

    def _get_api_key(self) -> str:
        key = os.environ.get(self.api_key_env, "").strip()
        if not key:
            raise ModelError(
                f"Missing API credentials: environment variable {self.api_key_env} is not set."
            )
        return key

    def build_request_body(self, context: InferenceContext) -> dict[str, object]:
        system_block: dict[str, object] = {"type": "text", "text": context.system_instructions}
        if self.enable_prompt_caching:
            system_block["cache_control"] = {"type": "ephemeral"}

        user_content: list[dict[str, object]] = []
        if context.image is not None:
            png_bytes = _encode_png_rgb(context.image)
            user_content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": base64.b64encode(png_bytes).decode("ascii"),
                    },
                }
            )
        user_content.append(
            {
                "type": "text",
                "text": json.dumps(context.to_prompt_payload()),
            }
        )
        return {
            "model": self.model_id,
            "max_tokens": self.max_tokens,
            "system": [system_block],
            "messages": [{"role": "user", "content": user_content}],
        }

    def _post_json(self, body: dict[str, object], api_key: str) -> dict[str, object]:
        req = urllib.request.Request(
            self.API_URL,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": self.API_VERSION,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise ModelRateLimitError(f"Anthropic rate limit (429): {exc.reason}") from exc
            raise ModelError(f"Anthropic HTTP error {exc.code}: {exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise ModelError(f"Anthropic network error: {exc.reason}") from exc

    async def propose_action(
        self,
        context: InferenceContext,
        request_id: str,
        cancellation_token: CancellationToken,
    ) -> ModelResponse:
        api_key = self._get_api_key()
        body = self.build_request_body(context)
        start_ns = monotonic_ns()
        loop = asyncio.get_running_loop()
        raw_resp = await loop.run_in_executor(None, self._post_json, body, api_key)
        latency_ms = (monotonic_ns() - start_ns) / 1_000_000.0

        usage_obj = raw_resp.get("usage", {})
        tokens_in = int(usage_obj.get("input_tokens", 0)) if isinstance(usage_obj, dict) else 0
        tokens_out = int(usage_obj.get("output_tokens", 0)) if isinstance(usage_obj, dict) else 0
        cache_read = (
            int(usage_obj.get("cache_read_input_tokens", 0)) if isinstance(usage_obj, dict) else 0
        )
        cost = (tokens_in / 1_000_000.0) * self.input_cost_per_mtok + (
            tokens_out / 1_000_000.0
        ) * self.output_cost_per_mtok
        usage = ModelUsage(
            tokens_input=tokens_in,
            tokens_output=tokens_out,
            cache_read_tokens=cache_read,
            estimated_cost_usd=cost,
            latency_ms=latency_ms,
            cancelled=cancellation_token.is_cancelled,
        )

        text_parts: list[str] = []
        content = raw_resp.get("content", [])
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    text_parts.append(str(block.get("text", "")))
        raw_text = "\n".join(text_parts).strip()
        proposal = parse_action_json(
            raw_text,
            request_id=request_id,
            default_screen_revision=context.screen_revision,
            default_intent_revision=context.intent_revision,
            default_window_id=context.frame_metadata.active_window_id,
        )
        return ModelResponse(
            request_id=request_id,
            proposal=proposal,
            usage=usage,
            provider=self.provider,
            model_id=self.model_id,
            raw_output=raw_text,
            cache_hit=cache_read > 0,
        )


class GeminiAdapter(ModelAdapter):
    """Real API-backed adapter for Google Gemini generateContent REST API (free-tier friendly).

    Uses stdlib `urllib` so no third-party HTTP dependency is required.
    Reads `GEMINI_API_KEY` from the environment and passes it via the `x-goog-api-key`
    header (never hardcoded and never placed in URL query strings).
    """

    provider = "gemini"
    supports_streaming = False
    supports_prompt_caching = False
    API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

    def __init__(
        self,
        model_id: str = "gemini-2.5-flash",
        *,
        api_key_env: str = "GEMINI_API_KEY",
        max_output_tokens: int = 256,
        temperature: float = 0.2,
        input_cost_per_mtok: float = 0.0,
        output_cost_per_mtok: float = 0.0,
        timeout_seconds: float = 15.0,
    ) -> None:
        self.model_id = model_id
        self.api_key_env = api_key_env
        self.max_output_tokens = max_output_tokens
        self.temperature = temperature
        self.input_cost_per_mtok = input_cost_per_mtok
        self.output_cost_per_mtok = output_cost_per_mtok
        self.timeout_seconds = timeout_seconds

    def _get_api_key(self) -> str:
        key = os.environ.get(self.api_key_env, "").strip()
        if not key:
            raise ModelError(
                f"Missing API credentials: environment variable {self.api_key_env} is not set."
            )
        return key

    @property
    def endpoint_url(self) -> str:
        return f"{self.API_BASE}/{self.model_id}:generateContent"

    def build_request_body(self, context: InferenceContext) -> dict[str, object]:
        parts: list[dict[str, object]] = [
            {"text": json.dumps(context.to_prompt_payload())},
        ]
        if context.image is not None:
            png_bytes = _encode_png_rgb(context.image)
            parts.append(
                {
                    "inline_data": {
                        "mime_type": "image/png",
                        "data": base64.b64encode(png_bytes).decode("ascii"),
                    }
                }
            )
        return {
            "system_instruction": {
                "parts": [{"text": context.system_instructions}],
            },
            "contents": [
                {
                    "role": "user",
                    "parts": parts,
                }
            ],
            "generationConfig": {
                "temperature": self.temperature,
                "maxOutputTokens": self.max_output_tokens,
                "responseMimeType": "application/json",
            },
        }

    def _post_json(self, body: dict[str, object], api_key: str) -> dict[str, object]:
        req = urllib.request.Request(
            self.endpoint_url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise ModelRateLimitError(f"Gemini rate limit (429): {exc.reason}") from exc
            raise ModelError(f"Gemini HTTP error {exc.code}: {exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise ModelError(f"Gemini network error: {exc.reason}") from exc

    def _parse_response(
        self,
        raw_resp: dict[str, object],
        context: InferenceContext,
        request_id: str,
        latency_ms: float,
        cancelled: bool,
    ) -> ModelResponse:
        usage_obj = raw_resp.get("usageMetadata", {})
        tokens_in = int(usage_obj.get("promptTokenCount", 0)) if isinstance(usage_obj, dict) else 0
        tokens_out = (
            int(usage_obj.get("candidatesTokenCount", 0)) if isinstance(usage_obj, dict) else 0
        )
        cache_read = (
            int(usage_obj.get("cachedContentTokenCount", 0)) if isinstance(usage_obj, dict) else 0
        )
        cost = (tokens_in / 1_000_000.0) * self.input_cost_per_mtok + (
            tokens_out / 1_000_000.0
        ) * self.output_cost_per_mtok
        usage = ModelUsage(
            tokens_input=tokens_in,
            tokens_output=tokens_out,
            cache_read_tokens=cache_read,
            estimated_cost_usd=cost,
            latency_ms=latency_ms,
            cancelled=cancelled,
        )

        text_parts: list[str] = []
        candidates = raw_resp.get("candidates", [])
        if isinstance(candidates, list) and candidates:
            first = candidates[0]
            if isinstance(first, dict):
                content = first.get("content", {})
                if isinstance(content, dict):
                    parts = content.get("parts", [])
                    if isinstance(parts, list):
                        for part in parts:
                            if isinstance(part, dict) and "text" in part:
                                text_parts.append(str(part["text"]))
        raw_text = "\n".join(text_parts).strip()
        proposal = parse_action_json(
            raw_text,
            request_id=request_id,
            default_screen_revision=context.screen_revision,
            default_intent_revision=context.intent_revision,
            default_window_id=context.frame_metadata.active_window_id,
        )
        return ModelResponse(
            request_id=request_id,
            proposal=proposal,
            usage=usage,
            provider=self.provider,
            model_id=self.model_id,
            raw_output=raw_text,
            cache_hit=cache_read > 0,
        )

    async def propose_action(
        self,
        context: InferenceContext,
        request_id: str,
        cancellation_token: CancellationToken,
    ) -> ModelResponse:
        api_key = self._get_api_key()
        body = self.build_request_body(context)
        start_ns = monotonic_ns()
        loop = asyncio.get_running_loop()
        raw_resp = await loop.run_in_executor(None, self._post_json, body, api_key)
        latency_ms = (monotonic_ns() - start_ns) / 1_000_000.0
        return self._parse_response(
            raw_resp,
            context,
            request_id,
            latency_ms,
            cancellation_token.is_cancelled,
        )


class OllamaAdapter(ModelAdapter):
    """Local Ollama multimodal adapter using `/api/chat` over stdlib `urllib`.

    Defaults to `http://localhost:11434` (override via `base_url`,
    `REFLEX_OLLAMA_URL`, or `OLLAMA_HOST`). No API key required and `$0.0` local cost.
    """

    provider = "ollama"
    supports_streaming = False
    supports_prompt_caching = False
    DEFAULT_BASE_URL = "http://localhost:11434"

    def __init__(
        self,
        model_id: str = "qwen3-vl:8b-instruct",
        *,
        base_url: Optional[str] = None,
        timeout_seconds: float = 180.0,
        keep_alive: str = "15m",
        num_predict: int = 2048,
        temperature: float = 0.1,
        json_mode: bool = False,
        max_image_width: int = 960,
        coordinate_scale: Optional[float] = None,
    ) -> None:
        self.model_id = model_id
        resolved = (
            base_url
            or os.environ.get("REFLEX_OLLAMA_URL")
            or os.environ.get("OLLAMA_HOST")
            or self.DEFAULT_BASE_URL
        ).strip()
        if not resolved.startswith(("http://", "https://")):
            resolved = f"http://{resolved}"
        self.base_url = resolved.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.keep_alive = keep_alive
        self.num_predict = num_predict
        self.temperature = temperature
        self.json_mode = json_mode
        self.max_image_width = max_image_width
        if coordinate_scale is None:
            lowered = model_id.lower()
            # Qwen3-VL / Qwen2.5-VL natively return normalized [0, 1000] pointer coordinates.
            self.coordinate_scale = (
                1000.0 if any(tag in lowered for tag in ("qwen3-vl", "qwen2.5-vl", "qwen2.5vl", "qwen-vl")) else 0.0
            )
        else:
            self.coordinate_scale = max(0.0, float(coordinate_scale))

    @property
    def endpoint_url(self) -> str:
        return f"{self.base_url}/api/chat"

    def build_request_body(self, context: InferenceContext) -> dict[str, object]:
        user_msg: dict[str, object] = {
            "role": "user",
            "content": json.dumps(context.to_prompt_payload()),
        }
        if context.image is not None:
            scaled = context.image.downscale_max_width(self.max_image_width)
            png_bytes = _encode_png_rgb(scaled)
            user_msg["images"] = [base64.b64encode(png_bytes).decode("ascii")]
        body: dict[str, object] = {
            "model": self.model_id,
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": {
                "num_predict": self.num_predict,
                "temperature": self.temperature,
            },
            "messages": [
                {"role": "system", "content": context.system_instructions},
                user_msg,
            ],
        }
        # Only apply Ollama's JSON grammar constraint when explicitly requested;
        # thinking models (e.g. qwen3-vl:8b) can stall or truncate inside `thinking`
        # under grammar-constrained output while Reflex validates JSON strictly anyway.
        if self.json_mode:
            body["format"] = "json"
        return body

    def _post_json(self, body: dict[str, object]) -> dict[str, object]:
        req = urllib.request.Request(
            self.endpoint_url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise ModelRateLimitError(f"Ollama rate limit (429): {exc.reason}") from exc
            raise ModelError(f"Ollama HTTP error {exc.code}: {exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise ModelError(
                f"Ollama unreachable at {self.endpoint_url}: {exc.reason}. "
                "Start Ollama with `ollama serve`."
            ) from exc

    def _parse_response(
        self,
        raw_resp: dict[str, object],
        context: InferenceContext,
        request_id: str,
        latency_ms: float,
        cancelled: bool,
    ) -> ModelResponse:
        tokens_in = int(raw_resp.get("prompt_eval_count", 0) or 0)
        tokens_out = int(raw_resp.get("eval_count", 0) or 0)
        usage = ModelUsage(
            tokens_input=tokens_in,
            tokens_output=tokens_out,
            cache_read_tokens=0,
            estimated_cost_usd=0.0,
            latency_ms=latency_ms,
            cancelled=cancelled,
        )
        msg = raw_resp.get("message", {})
        raw_text = str(msg.get("content", "")).strip() if isinstance(msg, dict) else ""
        if not raw_text:
            done_reason = raw_resp.get("done_reason", "unknown")
            thinking_len = len(str(msg.get("thinking", ""))) if isinstance(msg, dict) else 0
            raise ModelError(
                f"Ollama returned empty content (done_reason={done_reason}, "
                f"eval_count={tokens_out}, thinking_chars={thinking_len}). "
                "For thinking models like qwen3-vl:8b, raise num_predict or switch to a non-thinking vision model."
            )
        proposal = parse_action_json(
            raw_text,
            request_id=request_id,
            default_screen_revision=context.screen_revision,
            default_intent_revision=context.intent_revision,
            default_window_id=context.frame_metadata.active_window_id,
        )
        proposal = self._scale_coordinates(proposal, context)
        return ModelResponse(
            request_id=request_id,
            proposal=proposal,
            usage=usage,
            provider=self.provider,
            model_id=self.model_id,
            raw_output=raw_text,
            cache_hit=False,
        )

    def _scale_coordinates(
        self, proposal: ActionProposal, context: InferenceContext
    ) -> ActionProposal:
        """Map normalized VLM coordinates (e.g. Qwen3-VL [0, 1000]) into logical pixels."""
        scale = self.coordinate_scale
        if scale <= 0 or proposal.x is None or proposal.y is None:
            return proposal
        if not (0 <= proposal.x <= scale and 0 <= proposal.y <= scale):
            return proposal
        if context.crop_region is not None:
            origin_x = context.crop_region.x
            origin_y = context.crop_region.y
            width = context.crop_region.width
            height = context.crop_region.height
        else:
            geo = context.frame_metadata.geometry
            origin_x = geo.origin_x
            origin_y = geo.origin_y
            width = geo.width
            height = geo.height
        scaled_x = int(round(origin_x + (proposal.x / scale) * width))
        scaled_y = int(round(origin_y + (proposal.y / scale) * height))
        # Clamp strictly inside target bounds so edge clicks stay valid.
        scaled_x = max(origin_x, min(origin_x + width - 1, scaled_x))
        scaled_y = max(origin_y, min(origin_y + height - 1, scaled_y))
        return replace(proposal, x=scaled_x, y=scaled_y)

    async def propose_action(
        self,
        context: InferenceContext,
        request_id: str,
        cancellation_token: CancellationToken,
    ) -> ModelResponse:
        body = self.build_request_body(context)
        start_ns = monotonic_ns()
        loop = asyncio.get_running_loop()
        raw_resp = await loop.run_in_executor(None, self._post_json, body)
        latency_ms = (monotonic_ns() - start_ns) / 1_000_000.0
        return self._parse_response(
            raw_resp,
            context,
            request_id,
            latency_ms,
            cancellation_token.is_cancelled,
        )


@dataclass(frozen=True)
class InferenceEngineConfig:
    max_rps: float = 2.0
    timeout_seconds: float = 5.0
    max_retries: int = 1
    retry_backoff_seconds: float = 0.05
    per_task_budget_usd: float = 0.50
    daily_budget_usd: float = 5.00


class InferenceEngine:
    """Rate-limited, budgeted, retry-capable inference orchestrator enforcing invalidation."""

    def __init__(
        self,
        adapter: ModelAdapter,
        *,
        shared_state: SharedRuntimeState,
        event_bus: EventBus,
        metrics: MetricsCollector,
        config: Optional[InferenceEngineConfig] = None,
        clock_s: Callable[[], float] = time.monotonic,
    ) -> None:
        self.adapter = adapter
        self.state = shared_state
        self.event_bus = event_bus
        self.metrics = metrics
        self.config = config or InferenceEngineConfig()
        self._clock_s = clock_s
        self._call_timestamps: Deque[float] = deque()

    def _check_budget(self) -> None:
        if self.state.spent_task_usd >= self.config.per_task_budget_usd:
            raise BudgetExceededError(
                f"Per-task budget exhausted (${self.state.spent_task_usd:.4f} >= "
                f"${self.config.per_task_budget_usd:.4f})"
            )
        if self.state.spent_daily_usd >= self.config.daily_budget_usd:
            raise BudgetExceededError(
                f"Daily budget exhausted (${self.state.spent_daily_usd:.4f} >= "
                f"${self.config.daily_budget_usd:.4f})"
            )

    def _check_rate_limit(self) -> None:
        now = self._clock_s()
        while self._call_timestamps and (now - self._call_timestamps[0]) >= 1.0:
            self._call_timestamps.popleft()
        if len(self._call_timestamps) >= max(1, int(self.config.max_rps)):
            raise ModelRateLimitError(
                f"Local inference rate limit reached ({self.config.max_rps} RPS)"
            )
        self._call_timestamps.append(now)

    async def request_action(
        self,
        context: InferenceContext,
        cts: Optional[CancellationTokenSource] = None,
    ) -> Optional[ActionProposal]:
        """Run one budgeted, retried inference call; discard stale or cancelled outputs."""
        req_id = cts.request_id if cts else f"inf-{uuid.uuid4().hex[:10]}"
        token_src = cts or CancellationTokenSource(
            request_id=req_id,
            intent_revision=context.intent_revision,
            screen_revision=context.screen_revision,
        )
        self._check_budget()
        self._check_rate_limit()
        self.state.register_token(token_src)
        last_error: Optional[Exception] = None

        try:
            for attempt in range(self.config.max_retries + 1):
                if token_src.is_cancelled:
                    self.metrics.inc("cancellations")
                    return None
                try:
                    self.metrics.inc("model_calls")
                    response = await asyncio.wait_for(
                        self.adapter.propose_action(context, req_id, token_src.token),
                        timeout=self.config.timeout_seconds,
                    )
                except asyncio.TimeoutError as exc:
                    last_error = ModelTimeoutError(
                        f"Inference {req_id} timed out after {self.config.timeout_seconds}s"
                    )
                    self.event_bus.emit(
                        "inference_timeout",
                        EventCategory.INFERENCE,
                        severity=EventSeverity.WARNING,
                        request_id=req_id,
                        payload={"attempt": attempt + 1, "error": str(last_error)},
                    )
                    if attempt < self.config.max_retries and not token_src.is_cancelled:
                        await asyncio.sleep(self.config.retry_backoff_seconds * (2**attempt))
                        continue
                    raise last_error from exc
                except ActionSchemaError as exc:
                    self.event_bus.emit(
                        "inference_schema_error",
                        EventCategory.INFERENCE,
                        severity=EventSeverity.ERROR,
                        request_id=req_id,
                        payload={"error": str(exc)},
                    )
                    raise
                except ModelError as exc:
                    last_error = exc
                    self.event_bus.emit(
                        "inference_error",
                        EventCategory.INFERENCE,
                        severity=EventSeverity.ERROR,
                        request_id=req_id,
                        payload={"attempt": attempt + 1, "error": str(exc)},
                    )
                    if attempt < self.config.max_retries and not token_src.is_cancelled:
                        await asyncio.sleep(self.config.retry_backoff_seconds * (2**attempt))
                        continue
                    raise

                # Always account for tokens/cost even if cancelled (COST-05).
                usage = response.usage
                self.state.record_spend(usage.estimated_cost_usd)
                self.metrics.record_usage(
                    usage.tokens_input, usage.tokens_output, usage.estimated_cost_usd
                )
                self.metrics.record_latency("inference_ms", usage.latency_ms)

                proposal = response.proposal
                is_stale = (
                    token_src.is_cancelled
                    or proposal is None
                    or proposal.intent_revision != self.state.intent_revision
                    or self.state.paused
                    or self.state.stopped
                )
                if is_stale:
                    self.metrics.inc("stale_proposals_rejected")
                    self.event_bus.emit(
                        "stale_proposal_rejected",
                        EventCategory.INFERENCE,
                        severity=EventSeverity.WARNING,
                        request_id=req_id,
                        intent_revision=self.state.intent_revision,
                        payload={
                            "cancelled": token_src.is_cancelled,
                            "cost_usd": usage.estimated_cost_usd,
                            "tokens_in": usage.tokens_input,
                            "tokens_out": usage.tokens_output,
                        },
                    )
                    return None

                self.event_bus.emit(
                    "action_proposed",
                    EventCategory.INFERENCE,
                    request_id=req_id,
                    intent_revision=proposal.intent_revision,
                    screen_revision=proposal.screen_revision,
                    payload={
                        "action": proposal.action.value,
                        "target": proposal.target_description,
                        "latency_ms": round(usage.latency_ms, 2),
                        "cost_usd": usage.estimated_cost_usd,
                        "cache_hit": response.cache_hit,
                    },
                )
                return proposal
            if last_error is not None:
                raise last_error
            return None
        finally:
            self.state.release_token(req_id)
