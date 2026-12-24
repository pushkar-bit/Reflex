"""Post-action outcome verifier and bounded recovery tracker."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from reflex.contracts.actions import ActionProposal, ActionType
from reflex.contracts.frames import FramePacket
from reflex.perception.images import RawImage, mean_abs_diff


@dataclass(frozen=True)
class VerificationOutcome:
    verified: bool
    reason: str
    evidence: str
    visual_diff: float = 0.0


class OutcomeVerifier:
    """Checks whether an executed action actually produced an observed result."""

    def __init__(self, min_visual_diff: float = 0.005) -> None:
        self.min_visual_diff = min_visual_diff

    def verify(
        self,
        proposal: ActionProposal,
        before_frame: FramePacket,
        after_frame: FramePacket,
        *,
        predicate: Optional[Callable[[], tuple[bool, str]]] = None,
    ) -> VerificationOutcome:
        if predicate is not None:
            ok, evidence = predicate()
            return VerificationOutcome(
                verified=ok,
                reason="Expected predicate satisfied" if ok else "Expected predicate failed",
                evidence=evidence,
            )

        if proposal.action in (ActionType.WAIT, ActionType.STOP):
            return VerificationOutcome(
                verified=True,
                reason=f"{proposal.action.value} requires no visual delta",
                evidence=f"{proposal.action.value}_completed",
            )

        if before_frame.metadata.active_window_id != after_frame.metadata.active_window_id:
            return VerificationOutcome(
                verified=True,
                reason="Active window changed after action",
                evidence=(
                    f"window:{before_frame.metadata.active_window_id}->"
                    f"{after_frame.metadata.active_window_id}"
                ),
            )

        if isinstance(before_frame.payload, RawImage) and isinstance(
            after_frame.payload, RawImage
        ):
            diff = mean_abs_diff(
                before_frame.payload.downsample_grayscale(32, 18),
                after_frame.payload.downsample_grayscale(32, 18),
            )
            if diff >= self.min_visual_diff:
                return VerificationOutcome(
                    verified=True,
                    reason="Observed visual state change after action",
                    evidence=f"visual_diff={diff:.4f}",
                    visual_diff=diff,
                )
            return VerificationOutcome(
                verified=False,
                reason="No observable change after action; re-observation required",
                evidence=f"visual_diff={diff:.4f}<{self.min_visual_diff:.4f}",
                visual_diff=diff,
            )

        rev_changed = after_frame.metadata.screen_revision > before_frame.metadata.screen_revision
        return VerificationOutcome(
            verified=rev_changed,
            reason="Screen revision incremented" if rev_changed else "No revision change observed",
            evidence=(
                f"rev:{before_frame.metadata.screen_revision}->"
                f"{after_frame.metadata.screen_revision}"
            ),
        )


class RecoveryTracker:
    """Bounds retries during recovery to prevent infinite retry loops."""

    def __init__(self, max_retries: int = 2) -> None:
        self.max_retries = max(0, max_retries)
        self._attempts: dict[str, int] = {}

    def record_failure(self, key: str) -> bool:
        """Increment retry count for key; return True if another retry is allowed."""
        count = self._attempts.get(key, 0) + 1
        self._attempts[key] = count
        return count <= self.max_retries

    def reset(self, key: Optional[str] = None) -> None:
        if key is None:
            self._attempts.clear()
        else:
            self._attempts.pop(key, None)
