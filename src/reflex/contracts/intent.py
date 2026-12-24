"""Typed contracts for voice transcripts, pointer samples, and intent revisions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping, Optional


class TranscriptKind(str, Enum):
    """Differentiates speculative partial speech from finalized instructions."""

    PARTIAL = "partial"
    FINAL = "final"


class IntentSource(str, Enum):
    """Origin channel for a user instruction revision."""

    VOICE = "voice"
    TYPED = "typed"
    RECIPE = "recipe"
    SYSTEM_INTERRUPT = "system_interrupt"
    HUMAN_TAKEOVER = "human_takeover"


@dataclass(frozen=True)
class TranscriptSegment:
    """Partial or final transcript segment with monotonic timing."""

    utterance_id: str
    kind: TranscriptKind
    text: str
    start_monotonic_ns: int
    end_monotonic_ns: int
    confidence: Optional[float] = None
    is_final_for_utterance: bool = False

    def __post_init__(self) -> None:
        if not self.utterance_id:
            raise ValueError("utterance_id must be non-empty")
        if self.start_monotonic_ns < 0 or self.end_monotonic_ns < self.start_monotonic_ns:
            raise ValueError(
                "Invalid monotonic span: "
                f"{self.start_monotonic_ns}..{self.end_monotonic_ns}"
            )
        if self.confidence is not None and not (0.0 <= self.confidence <= 1.0):
            raise ValueError(f"confidence must be in [0.0, 1.0], got {self.confidence}")
        if self.kind == TranscriptKind.FINAL and not self.is_final_for_utterance:
            object.__setattr__(self, "is_final_for_utterance", True)

    @property
    def authorizes_execution(self) -> bool:
        """Partial transcripts may prepare context, never authorize execution."""
        return self.kind == TranscriptKind.FINAL and bool(self.text.strip())

    def to_dict(self) -> dict[str, Any]:
        return {
            "utterance_id": self.utterance_id,
            "kind": self.kind.value,
            "text": self.text,
            "start_monotonic_ns": self.start_monotonic_ns,
            "end_monotonic_ns": self.end_monotonic_ns,
            "confidence": self.confidence,
            "is_final_for_utterance": self.is_final_for_utterance,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TranscriptSegment:
        return cls(
            utterance_id=str(data["utterance_id"]),
            kind=TranscriptKind(data["kind"]),
            text=str(data["text"]),
            start_monotonic_ns=int(data["start_monotonic_ns"]),
            end_monotonic_ns=int(data["end_monotonic_ns"]),
            confidence=None if data.get("confidence") is None else float(data["confidence"]),
            is_final_for_utterance=bool(data.get("is_final_for_utterance", False)),
        )


@dataclass(frozen=True)
class PointerSample:
    """Timestamped pointer position aligned with screen revisions for point-and-speak."""

    x: int
    y: int
    monotonic_ns: int
    screen_revision: int
    display_id: str = "primary"
    button_down: bool = False
    accessibility_element_id: Optional[str] = None
    accessibility_label: Optional[str] = None

    def __post_init__(self) -> None:
        if self.monotonic_ns < 0:
            raise ValueError(f"monotonic_ns must be >= 0, got {self.monotonic_ns}")
        if self.screen_revision < 0:
            raise ValueError(f"screen_revision must be >= 0, got {self.screen_revision}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "x": self.x,
            "y": self.y,
            "monotonic_ns": self.monotonic_ns,
            "screen_revision": self.screen_revision,
            "display_id": self.display_id,
            "button_down": self.button_down,
            "accessibility_element_id": self.accessibility_element_id,
            "accessibility_label": self.accessibility_label,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PointerSample:
        return cls(
            x=int(data["x"]),
            y=int(data["y"]),
            monotonic_ns=int(data["monotonic_ns"]),
            screen_revision=int(data["screen_revision"]),
            display_id=str(data.get("display_id", "primary")),
            button_down=bool(data.get("button_down", False)),
            accessibility_element_id=data.get("accessibility_element_id"),
            accessibility_label=data.get("accessibility_label"),
        )


@dataclass(frozen=True)
class IntentRevision:
    """Monotonically versioned instruction record used to cancel stale work."""

    intent_revision: int
    source: IntentSource
    text: str
    is_final: bool
    created_monotonic_ns: int
    utterance_id: Optional[str] = None
    screen_revision_at_start: int = 0
    supersedes_revision: Optional[int] = None

    def __post_init__(self) -> None:
        if self.intent_revision < 0:
            raise ValueError(f"intent_revision must be >= 0, got {self.intent_revision}")
        if self.created_monotonic_ns < 0:
            raise ValueError(
                f"created_monotonic_ns must be >= 0, got {self.created_monotonic_ns}"
            )
        if self.screen_revision_at_start < 0:
            raise ValueError(
                f"screen_revision_at_start must be >= 0, got {self.screen_revision_at_start}"
            )
        if (
            self.supersedes_revision is not None
            and self.supersedes_revision >= self.intent_revision
        ):
            raise ValueError(
                f"supersedes_revision ({self.supersedes_revision}) must be < "
                f"intent_revision ({self.intent_revision})"
            )

    @property
    def authorizes_execution(self) -> bool:
        """Only finalized non-empty user instructions or recipes may authorize actions."""
        return (
            self.is_final
            and self.source in (IntentSource.VOICE, IntentSource.TYPED, IntentSource.RECIPE)
            and bool(self.text.strip())
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent_revision": self.intent_revision,
            "source": self.source.value,
            "text": self.text,
            "is_final": self.is_final,
            "created_monotonic_ns": self.created_monotonic_ns,
            "utterance_id": self.utterance_id,
            "screen_revision_at_start": self.screen_revision_at_start,
            "supersedes_revision": self.supersedes_revision,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> IntentRevision:
        return cls(
            intent_revision=int(data["intent_revision"]),
            source=IntentSource(data["source"]),
            text=str(data["text"]),
            is_final=bool(data["is_final"]),
            created_monotonic_ns=int(data["created_monotonic_ns"]),
            utterance_id=data.get("utterance_id"),
            screen_revision_at_start=int(data.get("screen_revision_at_start", 0)),
            supersedes_revision=(
                None
                if data.get("supersedes_revision") is None
                else int(data["supersedes_revision"])
            ),
        )
