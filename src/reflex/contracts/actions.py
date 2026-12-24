"""Typed contracts for structured action proposals, validation, and execution outcomes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping, Optional, Tuple


class ActionType(str, Enum):
    """Structured action primitives supported by the execution boundary."""

    CLICK = "click"
    DOUBLE_CLICK = "double_click"
    TYPE = "type"
    SCROLL = "scroll"
    KEYPRESS = "keypress"
    HOTKEY = "hotkey"
    WAIT = "wait"
    STOP = "stop"


class AdvisoryRisk(str, Enum):
    """Advisory model-supplied risk level. Local policy always overrides this."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ValidationStatus(str, Enum):
    """Outcome of pre-execution target, freshness, and policy validation."""

    VALID = "valid"
    STALE_INTENT = "stale_intent"
    STALE_SCREEN = "stale_screen"
    TARGET_MOVED = "target_moved"
    WINDOW_CHANGED = "window_changed"
    OUT_OF_BOUNDS = "out_of_bounds"
    APPROVAL_REQUIRED = "approval_required"
    PAUSED_FOR_USER = "paused_for_user"
    DENIED_BY_POLICY = "denied_by_policy"
    INVALID_SCHEMA = "invalid_schema"


class ExecutionStatus(str, Enum):
    """Outcome of attempting to execute a validated action."""

    EXECUTED = "executed"
    DRY_RUN = "dry_run"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    FAILED = "failed"


@dataclass(frozen=True)
class ActionProposal:
    """Strict structured action proposal emitted by inference or recipes."""

    request_id: str
    action: ActionType
    screen_revision: int
    intent_revision: int
    target_description: str
    advisory_risk: AdvisoryRisk = AdvisoryRisk.MEDIUM
    x: Optional[int] = None
    y: Optional[int] = None
    element_ref: Optional[str] = None
    text: Optional[str] = None
    key: Optional[str] = None
    keys: Tuple[str, ...] = ()
    scroll_dx: int = 0
    scroll_dy: int = 0
    wait_ms: int = 0
    target_window_id: Optional[str] = None
    created_monotonic_ns: int = 0

    def __post_init__(self) -> None:
        if not self.request_id:
            raise ValueError("request_id must be non-empty")
        if self.screen_revision < 0:
            raise ValueError(f"screen_revision must be >= 0, got {self.screen_revision}")
        if self.intent_revision < 0:
            raise ValueError(f"intent_revision must be >= 0, got {self.intent_revision}")
        if not self.target_description.strip():
            raise ValueError("target_description must be non-empty")
        if self.created_monotonic_ns < 0:
            raise ValueError(
                f"created_monotonic_ns must be >= 0, got {self.created_monotonic_ns}"
            )
        if self.wait_ms < 0:
            raise ValueError(f"wait_ms must be >= 0, got {self.wait_ms}")

        # Per-action required fields
        if self.action in (ActionType.CLICK, ActionType.DOUBLE_CLICK):
            has_coords = self.x is not None and self.y is not None
            if not (has_coords or self.element_ref):
                raise ValueError(
                    f"{self.action.value} requires (x, y) coordinates or element_ref"
                )
            if (self.x is None) != (self.y is None):
                raise ValueError("x and y must both be provided or both be None")
        elif self.action == ActionType.TYPE:
            if self.text is None or len(self.text) == 0:
                raise ValueError("type action requires non-empty text")
        elif self.action == ActionType.KEYPRESS:
            if not self.key:
                raise ValueError("keypress action requires key")
        elif self.action == ActionType.HOTKEY:
            if not self.keys:
                raise ValueError("hotkey action requires at least one key in keys")
        elif self.action == ActionType.SCROLL:
            if self.scroll_dx == 0 and self.scroll_dy == 0:
                raise ValueError("scroll action requires non-zero scroll_dx or scroll_dy")

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "action": self.action.value,
            "screen_revision": self.screen_revision,
            "intent_revision": self.intent_revision,
            "target_description": self.target_description,
            "advisory_risk": self.advisory_risk.value,
            "x": self.x,
            "y": self.y,
            "element_ref": self.element_ref,
            "text": self.text,
            "key": self.key,
            "keys": list(self.keys),
            "scroll_dx": self.scroll_dx,
            "scroll_dy": self.scroll_dy,
            "wait_ms": self.wait_ms,
            "target_window_id": self.target_window_id,
            "created_monotonic_ns": self.created_monotonic_ns,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ActionProposal:
        raw_risk = data.get("advisory_risk", data.get("risk", AdvisoryRisk.MEDIUM.value))
        return cls(
            request_id=str(data["request_id"]),
            action=ActionType(data["action"]),
            screen_revision=int(data["screen_revision"]),
            intent_revision=int(data["intent_revision"]),
            target_description=str(data["target_description"]),
            advisory_risk=AdvisoryRisk(raw_risk),
            x=None if data.get("x") is None else int(data["x"]),
            y=None if data.get("y") is None else int(data["y"]),
            element_ref=data.get("element_ref"),
            text=data.get("text"),
            key=data.get("key"),
            keys=tuple(str(k) for k in data.get("keys", ())),
            scroll_dx=int(data.get("scroll_dx", 0)),
            scroll_dy=int(data.get("scroll_dy", 0)),
            wait_ms=int(data.get("wait_ms", 0)),
            target_window_id=data.get("target_window_id"),
            created_monotonic_ns=int(data.get("created_monotonic_ns", 0)),
        )


@dataclass(frozen=True)
class ValidationResult:
    """Result returned by the pre-execution validator and policy engine."""

    request_id: str
    status: ValidationStatus
    reason: str
    validated_monotonic_ns: int
    policy_rule_id: Optional[str] = None
    region_score: Optional[float] = None

    @property
    def is_valid(self) -> bool:
        return self.status == ValidationStatus.VALID

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "status": self.status.value,
            "reason": self.reason,
            "validated_monotonic_ns": self.validated_monotonic_ns,
            "policy_rule_id": self.policy_rule_id,
            "region_score": self.region_score,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ValidationResult:
        return cls(
            request_id=str(data["request_id"]),
            status=ValidationStatus(data["status"]),
            reason=str(data["reason"]),
            validated_monotonic_ns=int(data["validated_monotonic_ns"]),
            policy_rule_id=data.get("policy_rule_id"),
            region_score=(
                None if data.get("region_score") is None else float(data["region_score"])
            ),
        )


@dataclass(frozen=True)
class ExecutionResult:
    """Result emitted by the serialized input executor."""

    request_id: str
    status: ExecutionStatus
    action: ActionType
    started_monotonic_ns: int
    finished_monotonic_ns: int
    message: str = ""
    reversible: bool = False
    error: Optional[str] = None

    def __post_init__(self) -> None:
        if self.started_monotonic_ns < 0 or self.finished_monotonic_ns < self.started_monotonic_ns:
            raise ValueError(
                "Invalid execution monotonic span: "
                f"{self.started_monotonic_ns}..{self.finished_monotonic_ns}"
            )

    @property
    def duration_ms(self) -> float:
        return (self.finished_monotonic_ns - self.started_monotonic_ns) / 1_000_000.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "status": self.status.value,
            "action": self.action.value,
            "started_monotonic_ns": self.started_monotonic_ns,
            "finished_monotonic_ns": self.finished_monotonic_ns,
            "duration_ms": self.duration_ms,
            "message": self.message,
            "reversible": self.reversible,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ExecutionResult:
        return cls(
            request_id=str(data["request_id"]),
            status=ExecutionStatus(data["status"]),
            action=ActionType(data["action"]),
            started_monotonic_ns=int(data["started_monotonic_ns"]),
            finished_monotonic_ns=int(data["finished_monotonic_ns"]),
            message=str(data.get("message", "")),
            reversible=bool(data.get("reversible", False)),
            error=data.get("error"),
        )
