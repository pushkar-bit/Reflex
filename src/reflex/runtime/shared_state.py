"""Versioned shared runtime state, single latest-frame slot, and bounded action channel."""

from __future__ import annotations

import threading
from collections import deque
from typing import Deque, Optional, Tuple

from reflex.contracts.actions import ActionProposal
from reflex.contracts.frames import FramePacket
from reflex.contracts.intent import (
    IntentRevision,
    IntentSource,
    PointerSample,
    TranscriptKind,
    TranscriptSegment,
)
from reflex.contracts.tasks import TaskCheckpoint
from reflex.contracts.time import monotonic_ns
from reflex.runtime.cancellation import CancellationTokenSource


class LatestFrameSlot:
    """Single-slot latest-frame buffer guaranteeing bounded memory (capacity = 1)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latest: Optional[FramePacket] = None
        self._last_consumed_frame_id: Optional[str] = None
        self._stored_count = 0
        self._dropped_count = 0
        self._read_count = 0

    @property
    def capacity(self) -> int:
        return 1

    @property
    def stored_count(self) -> int:
        with self._lock:
            return self._stored_count

    @property
    def dropped_count(self) -> int:
        with self._lock:
            return self._dropped_count

    @property
    def read_count(self) -> int:
        with self._lock:
            return self._read_count

    def put(self, frame: FramePacket) -> bool:
        """Replace the latest frame. Returns True if an unconsumed frame was overwritten."""
        with self._lock:
            overwrote = (
                self._latest is not None
                and self._latest.metadata.frame_id != self._last_consumed_frame_id
            )
            if overwrote:
                self._dropped_count += 1
            self._latest = frame
            self._stored_count += 1
            return overwrote

    def peek(self) -> Optional[FramePacket]:
        with self._lock:
            return self._latest

    def take_if_new(self) -> Optional[FramePacket]:
        """Return the latest frame only if it has not yet been consumed."""
        with self._lock:
            if self._latest is None:
                return None
            if self._latest.metadata.frame_id == self._last_consumed_frame_id:
                return None
            self._last_consumed_frame_id = self._latest.metadata.frame_id
            self._read_count += 1
            return self._latest

    def clear(self) -> None:
        with self._lock:
            self._latest = None
            self._last_consumed_frame_id = None


class BoundedActionChannel:
    """Bounded FIFO action channel that immediately purges stale-revision proposals."""

    def __init__(self, capacity: int = 8) -> None:
        if capacity < 1:
            raise ValueError(f"capacity must be >= 1, got {capacity}")
        self.capacity = capacity
        self._lock = threading.Lock()
        self._queue: Deque[ActionProposal] = deque()
        self._dropped_count = 0
        self._purged_count = 0

    @property
    def dropped_count(self) -> int:
        with self._lock:
            return self._dropped_count

    @property
    def purged_count(self) -> int:
        with self._lock:
            return self._purged_count

    def __len__(self) -> int:
        with self._lock:
            return len(self._queue)

    def put(self, proposal: ActionProposal) -> bool:
        """Enqueue a proposal; returns False if capacity is exceeded."""
        with self._lock:
            if len(self._queue) >= self.capacity:
                self._dropped_count += 1
                return False
            self._queue.append(proposal)
            return True

    def get_nowait(self) -> Optional[ActionProposal]:
        with self._lock:
            if not self._queue:
                return None
            return self._queue.popleft()

    def purge_stale(self, min_intent_revision: int) -> list[ActionProposal]:
        """Remove and return all queued proposals older than min_intent_revision."""
        purged: list[ActionProposal] = []
        with self._lock:
            kept: Deque[ActionProposal] = deque()
            for proposal in self._queue:
                if proposal.intent_revision < min_intent_revision:
                    purged.append(proposal)
                else:
                    kept.append(proposal)
            self._queue = kept
            self._purged_count += len(purged)
        return purged

    def clear(self) -> list[ActionProposal]:
        with self._lock:
            removed = list(self._queue)
            self._queue.clear()
            self._purged_count += len(removed)
            return removed


class SharedRuntimeState:
    """Thread-safe container for the PRD §6.2 shared state."""

    def __init__(
        self,
        action_channel_capacity: int = 8,
        pointer_history_capacity: int = 600,
    ) -> None:
        self._lock = threading.RLock()
        self.latest_frame = LatestFrameSlot()
        self.action_channel = BoundedActionChannel(capacity=action_channel_capacity)
        self._screen_revision = 0
        self._intent_revision = 0
        self._transcript_partial: Optional[TranscriptSegment] = None
        self._transcript_final: Optional[TranscriptSegment] = None
        self._current_intent: Optional[IntentRevision] = None
        self._task_checkpoint: Optional[TaskCheckpoint] = None
        self._pointer_history: Deque[PointerSample] = deque(maxlen=pointer_history_capacity)
        self._active_window_id: Optional[str] = None
        self._active_window_title: Optional[str] = None
        self._active_tokens: dict[str, CancellationTokenSource] = {}
        self._paused = False
        self._stopped = False
        self._capture_paused = False
        self._spent_task_usd = 0.0
        self._spent_daily_usd = 0.0

    @property
    def screen_revision(self) -> int:
        with self._lock:
            return self._screen_revision

    @property
    def intent_revision(self) -> int:
        with self._lock:
            return self._intent_revision

    @property
    def current_intent(self) -> Optional[IntentRevision]:
        with self._lock:
            return self._current_intent

    @property
    def transcript_partial(self) -> Optional[TranscriptSegment]:
        with self._lock:
            return self._transcript_partial

    @property
    def transcript_final(self) -> Optional[TranscriptSegment]:
        with self._lock:
            return self._transcript_final

    @property
    def task_checkpoint(self) -> Optional[TaskCheckpoint]:
        with self._lock:
            return self._task_checkpoint

    @property
    def active_window_id(self) -> Optional[str]:
        with self._lock:
            return self._active_window_id

    @property
    def active_window_title(self) -> Optional[str]:
        with self._lock:
            return self._active_window_title

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused

    @property
    def stopped(self) -> bool:
        with self._lock:
            return self._stopped

    @property
    def capture_paused(self) -> bool:
        with self._lock:
            return self._capture_paused

    @property
    def spent_task_usd(self) -> float:
        with self._lock:
            return self._spent_task_usd

    @property
    def spent_daily_usd(self) -> float:
        with self._lock:
            return self._spent_daily_usd

    def next_screen_revision(self) -> int:
        with self._lock:
            self._screen_revision += 1
            return self._screen_revision

    def update_active_window(
        self, window_id: Optional[str], window_title: Optional[str]
    ) -> bool:
        with self._lock:
            changed = (
                window_id != self._active_window_id
                or window_title != self._active_window_title
            )
            self._active_window_id = window_id
            self._active_window_title = window_title
            return changed

    def set_capture_paused(self, paused: bool) -> None:
        with self._lock:
            self._capture_paused = paused

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._paused = paused

    def set_stopped(self, stopped: bool) -> None:
        with self._lock:
            self._stopped = stopped

    def set_task_checkpoint(self, checkpoint: Optional[TaskCheckpoint]) -> None:
        with self._lock:
            self._task_checkpoint = checkpoint

    def record_spend(self, cost_usd: float) -> None:
        if cost_usd < 0:
            raise ValueError(f"cost_usd must be >= 0, got {cost_usd}")
        with self._lock:
            self._spent_task_usd += cost_usd
            self._spent_daily_usd += cost_usd

    def reset_task_spend(self) -> None:
        with self._lock:
            self._spent_task_usd = 0.0

    def record_pointer(self, sample: PointerSample) -> None:
        with self._lock:
            self._pointer_history.append(sample)

    def pointer_history_snapshot(self) -> Tuple[PointerSample, ...]:
        with self._lock:
            return tuple(self._pointer_history)

    def set_partial_transcript(self, segment: TranscriptSegment) -> None:
        with self._lock:
            self._transcript_partial = segment

    def bump_intent(
        self,
        *,
        source: IntentSource,
        text: str,
        is_final: bool,
        utterance_id: Optional[str] = None,
        created_ns: Optional[int] = None,
        cancel_reason: str = "intent_superseded",
    ) -> tuple[IntentRevision, list[ActionProposal], int]:
        """Advance intent_revision, cancel in-flight tokens, and purge stale actions."""
        with self._lock:
            prev = self._intent_revision
            self._intent_revision += 1
            rev = IntentRevision(
                intent_revision=self._intent_revision,
                source=source,
                text=text,
                is_final=is_final,
                created_monotonic_ns=monotonic_ns() if created_ns is None else created_ns,
                utterance_id=utterance_id,
                screen_revision_at_start=self._screen_revision,
                supersedes_revision=prev if prev > 0 else None,
            )
            self._current_intent = rev
            if is_final and source in (IntentSource.VOICE, IntentSource.TYPED):
                self._transcript_final = TranscriptSegment(
                    utterance_id=utterance_id or f"intent-{rev.intent_revision}",
                    kind=TranscriptKind.FINAL,
                    text=text,
                    start_monotonic_ns=rev.created_monotonic_ns,
                    end_monotonic_ns=rev.created_monotonic_ns,
                    is_final_for_utterance=True,
                )
            tokens_to_cancel = list(self._active_tokens.values())
            self._active_tokens.clear()
        purged = self.action_channel.purge_stale(rev.intent_revision)
        cancelled_count = 0
        for cts in tokens_to_cancel:
            if cts.cancel(cancel_reason):
                cancelled_count += 1
        return rev, purged, cancelled_count

    def register_token(self, cts: CancellationTokenSource) -> None:
        with self._lock:
            self._active_tokens[cts.request_id] = cts

    def release_token(self, request_id: str) -> None:
        with self._lock:
            self._active_tokens.pop(request_id, None)

    def cancel_all(self, reason: str) -> tuple[int, list[ActionProposal]]:
        with self._lock:
            tokens = list(self._active_tokens.values())
            self._active_tokens.clear()
        cancelled = sum(1 for cts in tokens if cts.cancel(reason))
        purged = self.action_channel.clear()
        return cancelled, purged
