"""Pre-execution validator with region-aware freshness, window checks, and duplicate prevention."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable, Optional

from reflex.contracts.actions import (
    ActionProposal,
    ActionType,
    ValidationResult,
    ValidationStatus,
)
from reflex.contracts.frames import FramePacket, Region
from reflex.contracts.policy import PolicyDecision
from reflex.contracts.time import monotonic_ns
from reflex.execution.approval_gate import ApprovalGate, PolicyEngine
from reflex.perception.images import RawImage, region_similarity


@dataclass(frozen=True)
class ValidatorConfig:
    target_region_radius: int = 24
    min_region_similarity: float = 0.90
    require_exact_screen_revision_without_image: bool = True
    dedup_window_seconds: float = 1.5


class TargetValidator:
    """Authoritative safety & freshness gate between proposals and desktop input (FR-06)."""

    def __init__(
        self,
        policy_engine: PolicyEngine,
        *,
        approval_gate: Optional[ApprovalGate] = None,
        config: Optional[ValidatorConfig] = None,
        clock_ns: Callable[[], int] = monotonic_ns,
    ) -> None:
        self.policy_engine = policy_engine
        self.approval_gate = approval_gate or ApprovalGate()
        self.config = config or ValidatorConfig()
        self._clock_ns = clock_ns
        self._lock = threading.Lock()
        self._recent_actions: dict[tuple[object, ...], int] = {}

    def _signature(self, proposal: ActionProposal) -> tuple[object, ...]:
        return (
            proposal.intent_revision,
            proposal.action.value,
            proposal.x,
            proposal.y,
            proposal.element_ref,
            proposal.text,
            proposal.key,
            proposal.keys,
        )

    def _is_duplicate(self, proposal: ActionProposal, now_ns: int) -> bool:
        if proposal.action in (ActionType.WAIT, ActionType.STOP):
            return False
        window_ns = int(self.config.dedup_window_seconds * 1_000_000_000)
        sig = self._signature(proposal)
        with self._lock:
            expired = [k for k, ts in self._recent_actions.items() if now_ns - ts > window_ns]
            for k in expired:
                self._recent_actions.pop(k, None)
            prev_ts = self._recent_actions.get(sig)
            return prev_ts is not None and (now_ns - prev_ts) <= window_ns

    def mark_executed(self, proposal: ActionProposal, now_ns: Optional[int] = None) -> None:
        ts = self._clock_ns() if now_ns is None else now_ns
        with self._lock:
            self._recent_actions[self._signature(proposal)] = ts

    def validate(
        self,
        proposal: ActionProposal,
        *,
        current_intent_revision: int,
        paused: bool,
        stopped: bool,
        current_frame: FramePacket,
        reference_frame: Optional[FramePacket] = None,
        in_scope: bool = True,
        in_approved_recipe: bool = False,
        target_region: Optional[Region] = None,
    ) -> ValidationResult:
        now_ns = self._clock_ns()

        # 1. Stop / pause state
        if stopped or paused:
            return ValidationResult(
                request_id=proposal.request_id,
                status=ValidationStatus.STALE_INTENT,
                reason="Agent is paused or stopped",
                validated_monotonic_ns=now_ns,
            )

        # 2. Intent currency
        if proposal.intent_revision != current_intent_revision:
            return ValidationResult(
                request_id=proposal.request_id,
                status=ValidationStatus.STALE_INTENT,
                reason=(
                    f"Proposal intent_revision {proposal.intent_revision} != "
                    f"current {current_intent_revision}"
                ),
                validated_monotonic_ns=now_ns,
            )

        # 3. Duplicate action prevention
        if self._is_duplicate(proposal, now_ns):
            return ValidationResult(
                request_id=proposal.request_id,
                status=ValidationStatus.STALE_SCREEN,
                reason="Duplicate action suppressed inside dedup window",
                validated_monotonic_ns=now_ns,
            )

        # 4. Local authoritative policy engine (ignores advisory risk label!)
        eval_result = self.policy_engine.evaluate(
            proposal,
            in_scope=in_scope,
            in_approved_recipe=in_approved_recipe,
        )
        if eval_result.decision == PolicyDecision.DENY:
            return ValidationResult(
                request_id=proposal.request_id,
                status=ValidationStatus.DENIED_BY_POLICY,
                reason=eval_result.reason,
                validated_monotonic_ns=now_ns,
                policy_rule_id=eval_result.rule_id,
            )
        if eval_result.decision == PolicyDecision.PAUSE_FOR_USER:
            return ValidationResult(
                request_id=proposal.request_id,
                status=ValidationStatus.PAUSED_FOR_USER,
                reason=eval_result.reason,
                validated_monotonic_ns=now_ns,
                policy_rule_id=eval_result.rule_id,
            )
        if eval_result.decision == PolicyDecision.REQUIRE_APPROVAL:
            if not self.approval_gate.is_approved(proposal, now_ns=now_ns):
                return ValidationResult(
                    request_id=proposal.request_id,
                    status=ValidationStatus.APPROVAL_REQUIRED,
                    reason=eval_result.reason,
                    validated_monotonic_ns=now_ns,
                    policy_rule_id=eval_result.rule_id,
                )

        # 5. Active window check
        if (
            proposal.target_window_id
            and current_frame.metadata.active_window_id
            and proposal.target_window_id != current_frame.metadata.active_window_id
        ):
            return ValidationResult(
                request_id=proposal.request_id,
                status=ValidationStatus.WINDOW_CHANGED,
                reason=(
                    f"Target window {proposal.target_window_id!r} != "
                    f"active {current_frame.metadata.active_window_id!r}"
                ),
                validated_monotonic_ns=now_ns,
                policy_rule_id=eval_result.rule_id,
            )

        # 6. Coordinate bounds check
        geom = current_frame.metadata.geometry
        if proposal.x is not None and proposal.y is not None:
            if not geom.contains(proposal.x, proposal.y):
                return ValidationResult(
                    request_id=proposal.request_id,
                    status=ValidationStatus.OUT_OF_BOUNDS,
                    reason=(
                        f"Coordinates ({proposal.x}, {proposal.y}) outside "
                        f"display {geom.width}x{geom.height}"
                    ),
                    validated_monotonic_ns=now_ns,
                    policy_rule_id=eval_result.rule_id,
                )

        # 7. Region-aware target freshness validation (fallback to full screen revision)
        score: Optional[float] = None
        if (
            reference_frame is not None
            and isinstance(reference_frame.payload, RawImage)
            and isinstance(current_frame.payload, RawImage)
            and (proposal.x is not None and proposal.y is not None or target_region is not None)
        ):
            region = target_region
            if region is None:
                assert proposal.x is not None and proposal.y is not None
                r = self.config.target_region_radius
                x0 = max(0, proposal.x - r)
                y0 = max(0, proposal.y - r)
                x1 = min(current_frame.payload.width, proposal.x + r)
                y1 = min(current_frame.payload.height, proposal.y + r)
                region = Region(x=x0, y=y0, width=max(1, x1 - x0), height=max(1, y1 - y0))
            score = region_similarity(reference_frame.payload, current_frame.payload, region)
            if score < self.config.min_region_similarity:
                return ValidationResult(
                    request_id=proposal.request_id,
                    status=ValidationStatus.TARGET_MOVED,
                    reason=(
                        f"Target region similarity {score:.3f} below "
                        f"threshold {self.config.min_region_similarity:.3f}"
                    ),
                    validated_monotonic_ns=now_ns,
                    policy_rule_id=eval_result.rule_id,
                    region_score=score,
                )
        elif (
            self.config.require_exact_screen_revision_without_image
            and proposal.action not in (ActionType.WAIT, ActionType.STOP)
            and proposal.screen_revision != current_frame.metadata.screen_revision
        ):
            return ValidationResult(
                request_id=proposal.request_id,
                status=ValidationStatus.STALE_SCREEN,
                reason=(
                    f"Screen revision changed ({proposal.screen_revision} -> "
                    f"{current_frame.metadata.screen_revision})"
                ),
                validated_monotonic_ns=now_ns,
                policy_rule_id=eval_result.rule_id,
            )

        return ValidationResult(
            request_id=proposal.request_id,
            status=ValidationStatus.VALID,
            reason="Fresh target validated and permitted by local policy",
            validated_monotonic_ns=now_ns,
            policy_rule_id=eval_result.rule_id,
            region_score=score,
        )
