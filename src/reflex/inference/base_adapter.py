"""Model-agnostic inference adapter interface, errors, and usage records."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional

from reflex.contracts.actions import ActionProposal
from reflex.inference.context_builder import InferenceContext
from reflex.runtime.cancellation import CancellationToken


class ModelError(RuntimeError):
    """Base error raised by a ModelAdapter."""


class ModelTimeoutError(ModelError):
    """Raised when inference exceeds configured timeout."""


class ModelRateLimitError(ModelError):
    """Raised when provider or local rate limit is exceeded."""


class BudgetExceededError(ModelError):
    """Raised when per-task or daily inference budget is exhausted."""


@dataclass(frozen=True)
class ModelUsage:
    """Token and cost telemetry returned by a model provider."""

    tokens_input: int = 0
    tokens_output: int = 0
    cache_read_tokens: int = 0
    estimated_cost_usd: float = 0.0
    latency_ms: float = 0.0
    cancelled: bool = False


@dataclass(frozen=True)
class ModelResponse:
    """Validated action proposal paired with usage metadata."""

    request_id: str
    proposal: Optional[ActionProposal]
    usage: ModelUsage
    provider: str
    model_id: str
    raw_output: str = ""
    cache_hit: bool = False


class ModelAdapter(ABC):
    """Replaceable multimodal model adapter interface (PRD FR-04)."""

    provider: str
    model_id: str
    supports_streaming: bool = False
    supports_prompt_caching: bool = False

    @abstractmethod
    async def propose_action(
        self,
        context: InferenceContext,
        request_id: str,
        cancellation_token: CancellationToken,
    ) -> ModelResponse:
        """Generate at most one validated ActionProposal for the given context."""

    async def aclose(self) -> None:
        """Release persistent HTTP connections if held."""
