"""Typed contracts for task checkpoints and reusable local recipes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping, Optional, Tuple


class StepStatus(str, Enum):
    """Status of an individual task step."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


class TaskStatus(str, Enum):
    """Lifecycle status of a checkpointed user task."""

    ACTIVE = "active"
    PAUSED = "paused"
    AWAITING_APPROVAL = "awaiting_approval"
    RECOVERING = "recovering"
    COMPLETED = "completed"
    ABORTED = "aborted"


@dataclass(frozen=True)
class TaskStep:
    """Single trackable step within a task checkpoint."""

    step_id: str
    description: str
    status: StepStatus = StepStatus.PENDING
    evidence: Optional[str] = None
    target_identifier: Optional[str] = None
    verified_monotonic_ns: Optional[int] = None

    def __post_init__(self) -> None:
        if not self.step_id or not self.description.strip():
            raise ValueError("TaskStep step_id and description must be non-empty")
        if self.status == StepStatus.COMPLETED and not self.evidence:
            raise ValueError(
                f"Step '{self.step_id}' cannot be marked COMPLETED without observed evidence"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "description": self.description,
            "status": self.status.value,
            "evidence": self.evidence,
            "target_identifier": self.target_identifier,
            "verified_monotonic_ns": self.verified_monotonic_ns,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TaskStep:
        return cls(
            step_id=str(data["step_id"]),
            description=str(data["description"]),
            status=StepStatus(data.get("status", StepStatus.PENDING.value)),
            evidence=data.get("evidence"),
            target_identifier=data.get("target_identifier"),
            verified_monotonic_ns=(
                None
                if data.get("verified_monotonic_ns") is None
                else int(data["verified_monotonic_ns"])
            ),
        )


@dataclass(frozen=True)
class TaskCheckpoint:
    """Compact persistent task state supporting pause, takeover, and resumption."""

    task_id: str
    goal: str
    intent_revision: int
    status: TaskStatus
    steps: Tuple[TaskStep, ...]
    updated_monotonic_ns: int
    schema_version: int = 1
    approval_required_step_id: Optional[str] = None
    failure_history: Tuple[str, ...] = ()
    recovery_notes: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.task_id or not self.goal.strip():
            raise ValueError("TaskCheckpoint task_id and goal must be non-empty")
        if self.intent_revision < 0:
            raise ValueError(f"intent_revision must be >= 0, got {self.intent_revision}")
        if self.updated_monotonic_ns < 0:
            raise ValueError(
                f"updated_monotonic_ns must be >= 0, got {self.updated_monotonic_ns}"
            )
        seen_ids: set[str] = set()
        for step in self.steps:
            if step.step_id in seen_ids:
                raise ValueError(f"Duplicate step_id in checkpoint: {step.step_id}")
            seen_ids.add(step.step_id)

    @property
    def completed_steps(self) -> Tuple[TaskStep, ...]:
        return tuple(s for s in self.steps if s.status == StepStatus.COMPLETED)

    @property
    def next_step(self) -> Optional[TaskStep]:
        for step in self.steps:
            if step.status in (StepStatus.IN_PROGRESS, StepStatus.PENDING):
                return step
        return None

    @property
    def pending_steps(self) -> Tuple[TaskStep, ...]:
        return tuple(s for s in self.steps if s.status == StepStatus.PENDING)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "goal": self.goal,
            "intent_revision": self.intent_revision,
            "status": self.status.value,
            "steps": [s.to_dict() for s in self.steps],
            "updated_monotonic_ns": self.updated_monotonic_ns,
            "schema_version": self.schema_version,
            "approval_required_step_id": self.approval_required_step_id,
            "failure_history": list(self.failure_history),
            "recovery_notes": self.recovery_notes,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TaskCheckpoint:
        return cls(
            task_id=str(data["task_id"]),
            goal=str(data["goal"]),
            intent_revision=int(data["intent_revision"]),
            status=TaskStatus(data["status"]),
            steps=tuple(TaskStep.from_dict(s) for s in data.get("steps", ())),
            updated_monotonic_ns=int(data["updated_monotonic_ns"]),
            schema_version=int(data.get("schema_version", 1)),
            approval_required_step_id=data.get("approval_required_step_id"),
            failure_history=tuple(str(e) for e in data.get("failure_history", ())),
            recovery_notes=data.get("recovery_notes"),
        )


@dataclass(frozen=True)
class RecipeStep:
    """Deterministic step inside an explicitly approved local recipe."""

    step_id: str
    action: str
    description: str
    parameters: Mapping[str, Any]
    verification_check: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.step_id or not self.action or not self.description.strip():
            raise ValueError("RecipeStep step_id, action, and description must be non-empty")

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "action": self.action,
            "description": self.description,
            "parameters": dict(self.parameters),
            "verification_check": self.verification_check,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RecipeStep:
        return cls(
            step_id=str(data["step_id"]),
            action=str(data["action"]),
            description=str(data["description"]),
            parameters=dict(data.get("parameters", {})),
            verification_check=data.get("verification_check"),
        )


@dataclass(frozen=True)
class Recipe:
    """Inspectable, editable local workflow requiring explicit approval before running."""

    recipe_id: str
    name: str
    preconditions: Tuple[str, ...]
    steps: Tuple[RecipeStep, ...]
    allowed_apps: Tuple[str, ...] = ()
    verification_checks: Tuple[str, ...] = ()
    on_mismatch: str = "pause_and_replan"
    approved: bool = False
    schema_version: int = 1

    def __post_init__(self) -> None:
        if not self.recipe_id or not self.name.strip():
            raise ValueError("Recipe recipe_id and name must be non-empty")
        if self.on_mismatch not in ("pause_and_replan", "pause", "abort"):
            raise ValueError(f"Unsupported on_mismatch policy: {self.on_mismatch}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "recipe_id": self.recipe_id,
            "name": self.name,
            "preconditions": list(self.preconditions),
            "steps": [s.to_dict() for s in self.steps],
            "allowed_apps": list(self.allowed_apps),
            "verification_checks": list(self.verification_checks),
            "on_mismatch": self.on_mismatch,
            "approved": self.approved,
            "schema_version": self.schema_version,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Recipe:
        return cls(
            recipe_id=str(data["recipe_id"]),
            name=str(data["name"]),
            preconditions=tuple(str(p) for p in data.get("preconditions", ())),
            steps=tuple(RecipeStep.from_dict(s) for s in data.get("steps", ())),
            allowed_apps=tuple(str(a) for a in data.get("allowed_apps", ())),
            verification_checks=tuple(str(v) for v in data.get("verification_checks", ())),
            on_mismatch=str(data.get("on_mismatch", "pause_and_replan")),
            approved=bool(data.get("approved", False)),
            schema_version=int(data.get("schema_version", 1)),
        )
