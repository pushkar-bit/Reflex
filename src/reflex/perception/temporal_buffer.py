"""Bounded temporal ring buffer and time-aligned point-and-speak target resolver (FR-08)."""

from __future__ import annotations

import math
import re
import threading
from collections import deque
from dataclasses import dataclass
from typing import Deque, Optional, Sequence, Tuple

from reflex.contracts.intent import PointerSample, TranscriptSegment
from reflex.perception.pointer_tracker import UIElementCandidate, match_candidates_at_point


_ORDINAL_MAP = {
    "first": 0,
    "1st": 0,
    "second": 1,
    "2nd": 1,
    "third": 2,
    "3rd": 2,
    "fourth": 3,
    "4th": 3,
    "fifth": 4,
    "5th": 4,
}


@dataclass(frozen=True)
class TemporalSnapshot:
    monotonic_ns: int
    screen_revision: int
    candidates: Tuple[UIElementCandidate, ...]


@dataclass(frozen=True)
class ResolvedReference:
    phrase: str
    resolved: Optional[UIElementCandidate]
    candidates: Tuple[UIElementCandidate, ...]
    needs_clarification: bool
    reason: str
    pointer_used: Optional[PointerSample]
    screen_revision: int


class TemporalBuffer:
    """Bounded local ring buffer aligning pointer samples, screen snapshots, and speech."""

    def __init__(self, max_pointers: int = 600, max_snapshots: int = 120) -> None:
        self._lock = threading.Lock()
        self._pointers: Deque[PointerSample] = deque(maxlen=max_pointers)
        self._snapshots: Deque[TemporalSnapshot] = deque(maxlen=max_snapshots)

    def record_pointer(self, sample: PointerSample) -> None:
        with self._lock:
            self._pointers.append(sample)

    def record_snapshot(
        self, monotonic_ns: int, screen_revision: int, candidates: Sequence[UIElementCandidate]
    ) -> None:
        with self._lock:
            self._snapshots.append(
                TemporalSnapshot(
                    monotonic_ns=monotonic_ns,
                    screen_revision=screen_revision,
                    candidates=tuple(candidates),
                )
            )

    def pointer_at(self, target_ns: int) -> Optional[PointerSample]:
        """Return pointer sample closest to (and preferably <=) target_ns."""
        with self._lock:
            if not self._pointers:
                return None
            before = [p for p in self._pointers if p.monotonic_ns <= target_ns]
            if before:
                return before[-1]
            return min(self._pointers, key=lambda p: abs(p.monotonic_ns - target_ns))

    def snapshot_at(self, target_ns: int) -> Optional[TemporalSnapshot]:
        with self._lock:
            if not self._snapshots:
                return None
            before = [s for s in self._snapshots if s.monotonic_ns <= target_ns]
            if before:
                return before[-1]
            return min(self._snapshots, key=lambda s: abs(s.monotonic_ns - target_ns))


class PointAndSpeakResolver:
    """Resolves deictic references ('this', 'that folder', 'the second one', 'here')."""

    def __init__(self, temporal_buffer: TemporalBuffer, proximity_px: int = 24) -> None:
        self.buffer = temporal_buffer
        self.proximity_px = proximity_px

    def resolve(self, segment: TranscriptSegment) -> ResolvedReference:
        text = segment.text.strip().lower()
        utterance_ns = segment.start_monotonic_ns
        pointer = self.buffer.pointer_at(utterance_ns)
        snapshot = self.buffer.snapshot_at(utterance_ns)
        rev = snapshot.screen_revision if snapshot else 0
        candidates = snapshot.candidates if snapshot else ()

        if not candidates:
            return ResolvedReference(
                phrase=segment.text,
                resolved=None,
                candidates=(),
                needs_clarification=True,
                reason="No screen/UI element candidates captured at utterance time",
                pointer_used=pointer,
                screen_revision=rev,
            )

        # Ordinal references ("the second one")
        for word, idx in _ORDINAL_MAP.items():
            if re.search(rf"\b{word}\b", text):
                ordered = sorted(candidates, key=lambda c: (c.region.y, c.region.x))
                if idx < len(ordered):
                    return ResolvedReference(
                        phrase=segment.text,
                        resolved=ordered[idx],
                        candidates=(ordered[idx],),
                        needs_clarification=False,
                        reason=f"Resolved ordinal '{word}' to item #{idx + 1}",
                        pointer_used=pointer,
                        screen_revision=rev,
                    )
                return ResolvedReference(
                    phrase=segment.text,
                    resolved=None,
                    candidates=tuple(ordered),
                    needs_clarification=True,
                    reason=f"Ordinal '{word}' exceeds available candidate count ({len(ordered)})",
                    pointer_used=pointer,
                    screen_revision=rev,
                )

        # Deictic pointer references ("this", "that", "here")
        if any(tok in text for tok in ("this", "that", "here")):
            if pointer is None:
                return ResolvedReference(
                    phrase=segment.text,
                    resolved=None,
                    candidates=candidates,
                    needs_clarification=True,
                    reason="No pointer history available at utterance time",
                    pointer_used=None,
                    screen_revision=rev,
                )
            direct = match_candidates_at_point(pointer, candidates, tolerance_px=0)
            # Filter by mentioned role if user said "that folder" / "this file"
            if "folder" in text:
                folder_filtered = [c for c in direct if "folder" in c.role.lower()]
                if folder_filtered:
                    direct = folder_filtered
            elif "file" in text:
                file_filtered = [c for c in direct if "file" in c.role.lower()]
                if file_filtered:
                    direct = file_filtered

            if len(direct) == 1:
                return ResolvedReference(
                    phrase=segment.text,
                    resolved=direct[0],
                    candidates=tuple(direct),
                    needs_clarification=False,
                    reason="Unique candidate under pointer at utterance time",
                    pointer_used=pointer,
                    screen_revision=rev,
                )
            if len(direct) > 1:
                return ResolvedReference(
                    phrase=segment.text,
                    resolved=None,
                    candidates=tuple(direct),
                    needs_clarification=True,
                    reason="Multiple overlapping candidates under pointer; clarification required",
                    pointer_used=pointer,
                    screen_revision=rev,
                )

            # Nearby visual fallback within proximity radius
            nearby = match_candidates_at_point(
                pointer, candidates, tolerance_px=self.proximity_px
            )
            if len(nearby) == 1:
                return ResolvedReference(
                    phrase=segment.text,
                    resolved=nearby[0],
                    candidates=tuple(nearby),
                    needs_clarification=False,
                    reason="Single nearby candidate at utterance time",
                    pointer_used=pointer,
                    screen_revision=rev,
                )
            if len(nearby) > 1:
                # Never guess when multiple nearby candidates are plausible
                ranked = sorted(
                    nearby,
                    key=lambda c: math.hypot(
                        (c.region.x + c.region.width / 2) - pointer.x,
                        (c.region.y + c.region.height / 2) - pointer.y,
                    ),
                )
                return ResolvedReference(
                    phrase=segment.text,
                    resolved=None,
                    candidates=tuple(ranked),
                    needs_clarification=True,
                    reason="Ambiguous nearby candidates; ask user to clarify",
                    pointer_used=pointer,
                    screen_revision=rev,
                )

        return ResolvedReference(
            phrase=segment.text,
            resolved=None,
            candidates=candidates,
            needs_clarification=True,
            reason="Could not resolve reference unambiguously",
            pointer_used=pointer,
            screen_revision=rev,
        )

    @staticmethod
    def revalidate_target(
        candidate: UIElementCandidate,
        current_candidates: Sequence[UIElementCandidate],
    ) -> bool:
        """Confirm the resolved target still exists in the same position at execution time."""
        for cur in current_candidates:
            if cur.element_id == candidate.element_id:
                return cur.region == candidate.region and cur.display_id == candidate.display_id
        return False
