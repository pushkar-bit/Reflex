"""Typed contracts for structured telemetry events and latency/cost metrics."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Optional


class EventCategory(str, Enum):
    """Logical subsystem category for telemetry events."""

    STATE = "state"
    PERCEPTION = "perception"
    VOICE = "voice"
    SCHEDULER = "scheduler"
    INFERENCE = "inference"
    VALIDATION = "validation"
    EXECUTION = "execution"
    TASK = "task"
    RECIPE = "recipe"
    SYSTEM = "system"


class EventSeverity(str, Enum):
    """Severity level for structured events."""

    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


@dataclass(frozen=True)
class TelemetryEvent:
    """Structured event record written to JSONL logs and broadcast to dashboard."""

    event_id: str
    event_type: str
    category: EventCategory
    monotonic_ns: int
    severity: EventSeverity = EventSeverity.INFO
    intent_revision: Optional[int] = None
    screen_revision: Optional[int] = None
    request_id: Optional[str] = None
    payload: Mapping[str, Any] = field(default_factory=dict)
    simulated: bool = False
    wall_time_iso: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.event_id or not self.event_type:
            raise ValueError("event_id and event_type must be non-empty")
        if self.monotonic_ns < 0:
            raise ValueError(f"monotonic_ns must be >= 0, got {self.monotonic_ns}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "category": self.category.value,
            "severity": self.severity.value,
            "monotonic_ns": self.monotonic_ns,
            "intent_revision": self.intent_revision,
            "screen_revision": self.screen_revision,
            "request_id": self.request_id,
            "payload": dict(self.payload),
            "simulated": self.simulated,
            "wall_time_iso": self.wall_time_iso,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TelemetryEvent:
        return cls(
            event_id=str(data["event_id"]),
            event_type=str(data["event_type"]),
            category=EventCategory(data["category"]),
            monotonic_ns=int(data["monotonic_ns"]),
            severity=EventSeverity(data.get("severity", EventSeverity.INFO.value)),
            intent_revision=data.get("intent_revision"),
            screen_revision=data.get("screen_revision"),
            request_id=data.get("request_id"),
            payload=dict(data.get("payload", {})),
            simulated=bool(data.get("simulated", False)),
            wall_time_iso=data.get("wall_time_iso"),
        )


@dataclass(frozen=True)
class MetricSample:
    """Single typed metric observation tagged as live or simulated."""

    name: str
    value: float
    unit: str
    monotonic_ns: int
    simulated: bool = False
    tags: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.name or not self.unit:
            raise ValueError("MetricSample name and unit must be non-empty")
        if self.monotonic_ns < 0:
            raise ValueError(f"monotonic_ns must be >= 0, got {self.monotonic_ns}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "unit": self.unit,
            "monotonic_ns": self.monotonic_ns,
            "simulated": self.simulated,
            "tags": dict(self.tags),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> MetricSample:
        return cls(
            name=str(data["name"]),
            value=float(data["value"]),
            unit=str(data["unit"]),
            monotonic_ns=int(data["monotonic_ns"]),
            simulated=bool(data.get("simulated", False)),
            tags={str(k): str(v) for k, v in dict(data.get("tags", {})).items()},
        )


@dataclass(frozen=True)
class LatencyBreakdown:
    """Separately measured latency stages from PRD §9."""

    speech_onset_to_pause_ms: Optional[float] = None
    speech_end_to_final_transcript_ms: Optional[float] = None
    final_intent_to_first_preview_ms: Optional[float] = None
    final_intent_to_first_correct_action_ms: Optional[float] = None
    inference_ms: Optional[float] = None
    validation_ms: Optional[float] = None
    execution_ms: Optional[float] = None
    tokens_input: int = 0
    tokens_output: int = 0
    estimated_cost_usd: float = 0.0
    simulated: bool = False

    def __post_init__(self) -> None:
        for attr in (
            "speech_onset_to_pause_ms",
            "speech_end_to_final_transcript_ms",
            "final_intent_to_first_preview_ms",
            "final_intent_to_first_correct_action_ms",
            "inference_ms",
            "validation_ms",
            "execution_ms",
        ):
            val = getattr(self, attr)
            if val is not None and val < 0:
                raise ValueError(f"{attr} must be >= 0, got {val}")
        if self.tokens_input < 0 or self.tokens_output < 0:
            raise ValueError("Token counts must be >= 0")
        if self.estimated_cost_usd < 0:
            raise ValueError("estimated_cost_usd must be >= 0")

    def to_dict(self) -> dict[str, Any]:
        return {
            "speech_onset_to_pause_ms": self.speech_onset_to_pause_ms,
            "speech_end_to_final_transcript_ms": self.speech_end_to_final_transcript_ms,
            "final_intent_to_first_preview_ms": self.final_intent_to_first_preview_ms,
            "final_intent_to_first_correct_action_ms": (
                self.final_intent_to_first_correct_action_ms
            ),
            "inference_ms": self.inference_ms,
            "validation_ms": self.validation_ms,
            "execution_ms": self.execution_ms,
            "tokens_input": self.tokens_input,
            "tokens_output": self.tokens_output,
            "estimated_cost_usd": self.estimated_cost_usd,
            "simulated": self.simulated,
        }
