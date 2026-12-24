"""Priority-aware scheduler and concurrent 4-worker asyncio runtime core."""

from __future__ import annotations

import asyncio
import heapq
import threading
import uuid
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Awaitable, Callable, Optional

from reflex.contracts.actions import ActionProposal
from reflex.contracts.frames import ChangeEvent, FramePacket
from reflex.contracts.intent import IntentRevision
from reflex.contracts.telemetry import EventCategory, EventSeverity
from reflex.contracts.time import monotonic_ns
from reflex.perception.change_detector import ChangeDetector
from reflex.perception.images import RawImage
from reflex.perception.screen_capture import CapturePermissionError, ScreenSource
from reflex.runtime.cancellation import CancellationTokenSource
from reflex.runtime.event_bus import EventBus
from reflex.runtime.shared_state import SharedRuntimeState
from reflex.runtime.state_machine import AgentState, StateMachine
from reflex.telemetry.metrics import MetricsCollector


class EventPriority(IntEnum):
    """Lower numeric value = higher scheduling priority."""

    STOP = 0
    INTERRUPT = 1
    USER_INTENT = 2
    EXECUTION_FEEDBACK = 3
    SCREEN_CHANGE = 4
    IDLE_TICK = 5


@dataclass(order=True)
class ScheduledEvent:
    """Priority-queue envelope ordered by (priority, sequence)."""

    priority: int
    sequence: int
    kind: str = field(compare=False)
    monotonic_ns: int = field(compare=False)
    intent_revision: int = field(default=0, compare=False)
    screen_revision: int = field(default=0, compare=False)
    payload: Any = field(default=None, compare=False)


class PriorityScheduler:
    """Bounded priority-aware event scheduler with screen-change coalescing."""

    def __init__(self, capacity: int = 64) -> None:
        if capacity < 1:
            raise ValueError(f"capacity must be >= 1, got {capacity}")
        self.capacity = capacity
        self._lock = threading.Lock()
        self._heap: list[ScheduledEvent] = []
        self._seq = 0
        self._dropped_count = 0
        self._coalesced_count = 0
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._wake: Optional[asyncio.Event] = None

    @property
    def dropped_count(self) -> int:
        with self._lock:
            return self._dropped_count

    @property
    def coalesced_count(self) -> int:
        with self._lock:
            return self._coalesced_count

    def __len__(self) -> int:
        with self._lock:
            return len(self._heap)

    def submit(
        self,
        priority: EventPriority,
        kind: str,
        *,
        intent_revision: int = 0,
        screen_revision: int = 0,
        payload: Any = None,
        event_monotonic_ns: Optional[int] = None,
    ) -> ScheduledEvent:
        now_ns = monotonic_ns() if event_monotonic_ns is None else event_monotonic_ns
        with self._lock:
            self._seq += 1
            item = ScheduledEvent(
                priority=int(priority),
                sequence=self._seq,
                kind=kind,
                monotonic_ns=now_ns,
                intent_revision=intent_revision,
                screen_revision=screen_revision,
                payload=payload,
            )

            # Coalesce duplicate pending SCREEN_CHANGE events to keep only the newest.
            if priority == EventPriority.SCREEN_CHANGE:
                for idx, existing in enumerate(self._heap):
                    if existing.priority == int(EventPriority.SCREEN_CHANGE):
                        self._heap[idx] = item
                        heapq.heapify(self._heap)
                        self._coalesced_count += 1
                        self._signal_locked()
                        return item

            if len(self._heap) >= self.capacity:
                # Evict lowest-priority item so STOP / INTERRUPT always wins.
                worst_idx = max(
                    range(len(self._heap)),
                    key=lambda i: (self._heap[i].priority, -self._heap[i].sequence),
                )
                if item.priority <= self._heap[worst_idx].priority:
                    del self._heap[worst_idx]
                    heapq.heapify(self._heap)
                    self._dropped_count += 1
                else:
                    self._dropped_count += 1
                    return item

            heapq.heappush(self._heap, item)
            self._signal_locked()
            return item

    def _signal_locked(self) -> None:
        if self._loop is not None and self._wake is not None:
            self._loop.call_soon_threadsafe(self._wake.set)

    def pop_nowait(self) -> Optional[ScheduledEvent]:
        with self._lock:
            if not self._heap:
                return None
            return heapq.heappop(self._heap)

    async def next_event(self, timeout: Optional[float] = None) -> Optional[ScheduledEvent]:
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._wake is None or self._loop is not loop:
                self._loop = loop
                self._wake = asyncio.Event()
            wake = self._wake
            if self._heap:
                return heapq.heappop(self._heap)
            wake.clear()
        try:
            if timeout is None:
                await wake.wait()
            else:
                await asyncio.wait_for(wake.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        return self.pop_nowait()


InferenceCallback = Callable[
    [FramePacket, IntentRevision, CancellationTokenSource], Awaitable[Optional[ActionProposal]]
]
ExecutionCallback = Callable[[ActionProposal], Awaitable[None]]
VoiceWorker = Callable[[asyncio.Event], Awaitable[None]]


class ConcurrentRuntime:
    """Four-worker concurrent runtime: observe, listen, infer, execute."""

    def __init__(
        self,
        screen_source: ScreenSource,
        *,
        change_detector: Optional[ChangeDetector] = None,
        shared_state: Optional[SharedRuntimeState] = None,
        state_machine: Optional[StateMachine] = None,
        event_bus: Optional[EventBus] = None,
        metrics: Optional[MetricsCollector] = None,
        scheduler: Optional[PriorityScheduler] = None,
        target_fps: float = 30.0,
        observe_only: bool = True,
        count_model_calls: bool = True,
        inference_cb: Optional[InferenceCallback] = None,
        execution_cb: Optional[ExecutionCallback] = None,
        voice_worker: Optional[VoiceWorker] = None,
        clock_ns: Callable[[], int] = monotonic_ns,
    ) -> None:
        self.screen_source = screen_source
        self.change_detector = change_detector or ChangeDetector()
        self.state = shared_state or SharedRuntimeState()
        self.state_machine = state_machine or StateMachine(clock_ns=clock_ns)
        self.event_bus = event_bus or EventBus(clock_ns=clock_ns)
        self.metrics = metrics or MetricsCollector()
        self.scheduler = scheduler or PriorityScheduler()
        self.target_fps = max(1.0, float(target_fps))
        self.observe_only = observe_only
        self.count_model_calls = count_model_calls
        self._inference_cb = inference_cb
        self._execution_cb = execution_cb
        self._voice_worker = voice_worker
        self._clock_ns = clock_ns
        self._stop_event: Optional[asyncio.Event] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop_requested = False
        self._tasks: list[asyncio.Task[None]] = []
        self._worker_errors: list[str] = []
        self._pending_inference_requests = 0

        # Wire state machine transitions into the EventBus (SM-03).
        self.state_machine.add_listener(self.event_bus.make_state_transition_handler())

    @property
    def worker_errors(self) -> list[str]:
        return list(self._worker_errors)

    def request_stop(self, reason: str = "shutdown") -> None:
        self.state.set_stopped(True)
        cancelled, purged = self.state.cancel_all(reason)
        if cancelled:
            self.metrics.inc("cancellations", cancelled)
        if purged:
            self.metrics.inc("stale_proposals_rejected", len(purged))
        self.scheduler.submit(
            EventPriority.STOP,
            "stop",
            intent_revision=self.state.intent_revision,
            screen_revision=self.state.screen_revision,
            payload={"reason": reason},
            event_monotonic_ns=self._clock_ns(),
        )
        self.state_machine.stop(
            reason,
            intent_revision=self.state.intent_revision,
            screen_revision=self.state.screen_revision,
        )
        self.event_bus.emit(
            "emergency_stop",
            EventCategory.SYSTEM,
            severity=EventSeverity.WARNING,
            intent_revision=self.state.intent_revision,
            screen_revision=self.state.screen_revision,
            payload={"reason": reason, "cancelled": cancelled, "purged": len(purged)},
        )
        self._stop_requested = True
        if self._loop is not None and self._stop_event is not None:
            self._loop.call_soon_threadsafe(self._stop_event.set)

    async def observe_screen(self) -> None:
        """Continuously capture frames into the single latest-frame slot and detect changes."""
        interval = 1.0 / self.target_fps
        loop = asyncio.get_running_loop()
        stop_event = self._stop_event or asyncio.Event()
        while not stop_event.is_set() and not self._stop_requested:
            tick_start = self._clock_ns()
            if self.state.capture_paused:
                await asyncio.sleep(min(interval, 0.05))
                continue
            try:
                packet = await loop.run_in_executor(
                    None, self.screen_source.capture, self.state.screen_revision
                )
            except CapturePermissionError as exc:
                self._worker_errors.append(str(exc))
                self.event_bus.emit(
                    "capture_permission_denied",
                    EventCategory.PERCEPTION,
                    severity=EventSeverity.CRITICAL,
                    payload={"error": str(exc)},
                )
                self.state.set_capture_paused(True)
                self.state_machine.pause("capture_permission_denied")
                return
            except Exception as exc:  # noqa: BLE001
                self._worker_errors.append(f"capture: {exc}")
                self.event_bus.emit(
                    "capture_error",
                    EventCategory.PERCEPTION,
                    severity=EventSeverity.ERROR,
                    payload={"error": str(exc)},
                )
                await asyncio.sleep(min(0.1, interval * 2))
                continue

            self.metrics.record_frame_timestamp(packet.metadata.monotonic_ns)
            overwrote = self.state.latest_frame.put(packet)
            if overwrote:
                self.metrics.inc("frames_dropped")
                self.event_bus.emit(
                    "frame_dropped",
                    EventCategory.PERCEPTION,
                    severity=EventSeverity.DEBUG,
                    screen_revision=self.state.screen_revision,
                    payload={"frame_id": packet.metadata.frame_id},
                )

            self.event_bus.emit(
                "frame_captured",
                EventCategory.PERCEPTION,
                severity=EventSeverity.DEBUG,
                screen_revision=self.state.screen_revision,
                payload={
                    "frame_id": packet.metadata.frame_id,
                    "fps": self.metrics.capture_fps(),
                },
            )

            win_changed = self.state.update_active_window(
                packet.metadata.active_window_id, packet.metadata.active_window_title
            )
            if isinstance(packet.payload, RawImage):
                change = self.change_detector.process_frame(
                    packet.payload,
                    frame_id=packet.metadata.frame_id,
                    monotonic_ns=packet.metadata.monotonic_ns,
                    current_revision=self.state.screen_revision,
                    active_window_id=packet.metadata.active_window_id,
                )
                if change is not None:
                    self._handle_change(change, win_changed)

            elapsed_s = max(0.0, (self._clock_ns() - tick_start) / 1_000_000_000.0)
            remaining = max(0.0, interval - elapsed_s)
            if remaining > 0:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(0)

    def _handle_change(self, change: ChangeEvent, window_changed: bool) -> None:
        new_rev = self.state.next_screen_revision()
        self.metrics.inc("changes_detected")
        if change.coalesced_frame_count > 1:
            self.metrics.inc("changes_coalesced", change.coalesced_frame_count - 1)
        self.event_bus.emit(
            "screen_change_detected",
            EventCategory.PERCEPTION,
            screen_revision=new_rev,
            intent_revision=self.state.intent_revision,
            payload={
                "frame_id": change.frame_id,
                "diff_score": round(change.diff_score, 4),
                "changed_regions": len(change.changed_regions),
                "coalesced_frames": change.coalesced_frame_count,
                "window_changed": change.active_window_changed or window_changed,
            },
        )
        # Only schedule inference if an active task/final intent exists and not observe_only.
        intent = self.state.current_intent
        if (
            not self.observe_only
            and intent is not None
            and intent.authorizes_execution
            and not self.state.paused
            and not self.state.stopped
        ):
            self.scheduler.submit(
                EventPriority.SCREEN_CHANGE,
                "screen_change",
                intent_revision=intent.intent_revision,
                screen_revision=new_rev,
                payload=change,
                event_monotonic_ns=change.monotonic_ns,
            )

    async def listen_to_voice(self) -> None:
        """Independently managed voice worker (delegates to injected adapter if provided)."""
        stop_event = self._stop_event or asyncio.Event()
        if self._voice_worker is not None:
            try:
                await self._voice_worker(stop_event)
            except Exception as exc:  # noqa: BLE001
                self._worker_errors.append(f"voice: {exc}")
                self.event_bus.emit(
                    "worker_error",
                    EventCategory.VOICE,
                    severity=EventSeverity.ERROR,
                    payload={"worker": "voice", "error": str(exc)},
                )
            return
        await stop_event.wait()

    async def infer_actions(self) -> None:
        """Consume highest-priority scheduled events using only the latest frame."""
        stop_event = self._stop_event or asyncio.Event()
        while not stop_event.is_set() and not self._stop_requested:
            evt = await self.scheduler.next_event(timeout=0.05)
            if evt is None:
                continue
            if evt.priority == int(EventPriority.STOP):
                stop_event.set()
                break
            if self.observe_only or self._inference_cb is None:
                continue
            if self.state.paused or self.state.stopped:
                continue
            intent = self.state.current_intent
            if intent is None or not intent.authorizes_execution:
                continue
            # Discard events belonging to superseded intent revisions.
            if evt.intent_revision and evt.intent_revision < self.state.intent_revision:
                self.metrics.inc("stale_proposals_rejected")
                continue

            frame = self.state.latest_frame.peek()
            if frame is None:
                continue

            req_id = f"req-{uuid.uuid4().hex[:10]}"
            cts = CancellationTokenSource(
                request_id=req_id,
                intent_revision=intent.intent_revision,
                screen_revision=self.state.screen_revision,
            )
            self.state.register_token(cts)
            self.event_bus.emit(
                "inference_scheduled",
                EventCategory.SCHEDULER,
                intent_revision=intent.intent_revision,
                screen_revision=cts.screen_revision,
                request_id=req_id,
                payload={"trigger": evt.kind, "frame_id": frame.metadata.frame_id},
            )
            try:
                if self.count_model_calls:
                    self.metrics.inc("model_calls")
                proposal = await self._inference_cb(frame, intent, cts)
            except Exception as exc:  # noqa: BLE001
                self._worker_errors.append(f"inference: {exc}")
                self.event_bus.emit(
                    "inference_error",
                    EventCategory.INFERENCE,
                    severity=EventSeverity.ERROR,
                    request_id=req_id,
                    payload={"error": str(exc)},
                )
                continue
            finally:
                self.state.release_token(req_id)

            if proposal is None:
                continue

            # Discard results from cancelled/superseded requests even if provider ignored cancel.
            if (
                cts.is_cancelled
                or self.state.paused
                or self.state.stopped
                or proposal.intent_revision != self.state.intent_revision
            ):
                self.metrics.inc("stale_proposals_rejected")
                self.event_bus.emit(
                    "stale_proposal_rejected",
                    EventCategory.SCHEDULER,
                    severity=EventSeverity.WARNING,
                    intent_revision=self.state.intent_revision,
                    screen_revision=self.state.screen_revision,
                    request_id=req_id,
                    payload={
                        "proposal_intent_rev": proposal.intent_revision,
                        "current_intent_rev": self.state.intent_revision,
                        "cancelled": cts.is_cancelled,
                    },
                )
                continue

            stored = self.state.action_channel.put(proposal)
            if not stored:
                self.metrics.inc("stale_proposals_rejected")
                self.event_bus.emit(
                    "action_channel_full",
                    EventCategory.SCHEDULER,
                    severity=EventSeverity.WARNING,
                    request_id=req_id,
                )

    async def execute_actions(self) -> None:
        """Single serialized consumer executing validated proposals."""
        stop_event = self._stop_event or asyncio.Event()
        while not stop_event.is_set() and not self._stop_requested:
            if self.observe_only or self._execution_cb is None:
                await asyncio.sleep(0.02)
                continue
            proposal = self.state.action_channel.get_nowait()
            if proposal is None:
                await asyncio.sleep(0.005)
                continue
            if self.state.paused or self.state.stopped:
                self.metrics.inc("stale_proposals_rejected")
                continue
            if proposal.intent_revision != self.state.intent_revision:
                self.metrics.inc("stale_proposals_rejected")
                continue
            try:
                await self._execution_cb(proposal)
            except Exception as exc:  # noqa: BLE001
                self._worker_errors.append(f"execution: {exc}")
                self.event_bus.emit(
                    "worker_error",
                    EventCategory.EXECUTION,
                    severity=EventSeverity.ERROR,
                    request_id=proposal.request_id,
                    payload={"worker": "execution", "error": str(exc)},
                )

    async def run(self, duration_seconds: Optional[float] = None) -> dict[str, Any]:
        """Start all 4 concurrent workers and run until stopped or duration expires."""
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        if self._stop_requested:
            self._stop_event.set()
        self.state.set_stopped(False)
        self._tasks = [
            asyncio.create_task(self.observe_screen(), name="observe_screen"),
            asyncio.create_task(self.listen_to_voice(), name="listen_to_voice"),
            asyncio.create_task(self.infer_actions(), name="infer_actions"),
            asyncio.create_task(self.execute_actions(), name="execute_actions"),
        ]
        try:
            if duration_seconds is not None:
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=duration_seconds)
                except asyncio.TimeoutError:
                    self._stop_event.set()
            else:
                await self._stop_event.wait()
        finally:
            self._stop_event.set()
            self._stop_requested = False
            for task in self._tasks:
                task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()
            self._loop = None
            self.screen_source.close()

        return self.metrics.snapshot(
            extra={
                "screen_revision": self.state.screen_revision,
                "intent_revision": self.state.intent_revision,
                "slot_dropped_frames": self.state.latest_frame.dropped_count,
                "scheduler_coalesced": self.scheduler.coalesced_count,
                "worker_errors": list(self._worker_errors),
                "observe_only": self.observe_only,
            }
        )
