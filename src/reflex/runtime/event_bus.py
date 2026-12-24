"""Bounded asynchronous event bus for telemetry, UI updates, and state transitions."""

from __future__ import annotations

import asyncio
import threading
import uuid
from collections import deque
from typing import Callable, Deque, Optional

from reflex.contracts.telemetry import EventCategory, EventSeverity, TelemetryEvent
from reflex.contracts.time import monotonic_ns, utc_iso_now
from reflex.runtime.state_machine import StateTransition


_CRITICAL_TYPES = frozenset(
    {
        "emergency_stop",
        "stop",
        "pause",
        "approval_required",
        "human_takeover",
        "worker_error",
        "capture_permission_denied",
    }
)


class EventSubscription:
    """Bounded subscriber queue preserving critical events under backpressure."""

    def __init__(self, subscriber_id: str, capacity: int = 256) -> None:
        if capacity < 1:
            raise ValueError(f"capacity must be >= 1, got {capacity}")
        self.subscriber_id = subscriber_id
        self.capacity = capacity
        self._queue: Deque[TelemetryEvent] = deque()
        self._dropped = 0
        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._notify: Optional[asyncio.Event] = None

    @property
    def dropped_count(self) -> int:
        with self._lock:
            return self._dropped

    def __len__(self) -> int:
        with self._lock:
            return len(self._queue)

    def offer(self, event: TelemetryEvent) -> bool:
        """Enqueue event without blocking. Drop oldest non-critical event when full."""
        is_critical = (
            event.severity in (EventSeverity.ERROR, EventSeverity.CRITICAL)
            or event.event_type in _CRITICAL_TYPES
        )
        with self._lock:
            if len(self._queue) >= self.capacity:
                if not is_critical:
                    self._dropped += 1
                    return False
                # Evict oldest non-critical item to make room for critical event.
                evicted = False
                for idx, existing in enumerate(self._queue):
                    existing_critical = (
                        existing.severity in (EventSeverity.ERROR, EventSeverity.CRITICAL)
                        or existing.event_type in _CRITICAL_TYPES
                    )
                    if not existing_critical:
                        del self._queue[idx]
                        self._dropped += 1
                        evicted = True
                        break
                if not evicted:
                    # All items are critical; drop oldest to bound memory strictly.
                    self._queue.popleft()
                    self._dropped += 1
            self._queue.append(event)
            loop = self._loop
            notify = self._notify
        if loop is not None and notify is not None:
            loop.call_soon_threadsafe(notify.set)
        return True

    def pop_nowait(self) -> Optional[TelemetryEvent]:
        with self._lock:
            if not self._queue:
                return None
            return self._queue.popleft()

    async def get(self, timeout: Optional[float] = None) -> Optional[TelemetryEvent]:
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._notify is None or self._loop is not loop:
                self._loop = loop
                self._notify = asyncio.Event()
            notify = self._notify
            if self._queue:
                return self._queue.popleft()
            notify.clear()
        try:
            if timeout is None:
                await notify.wait()
            else:
                await asyncio.wait_for(notify.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        return self.pop_nowait()


SyncEventHandler = Callable[[TelemetryEvent], None]


class EventBus:
    """Thread-safe bounded pub/sub bus for typed TelemetryEvent objects."""

    def __init__(
        self,
        default_capacity: int = 256,
        clock_ns: Callable[[], int] = monotonic_ns,
        simulated: bool = False,
    ) -> None:
        self._default_capacity = default_capacity
        self._clock_ns = clock_ns
        self._simulated = simulated
        self._lock = threading.RLock()
        self._subscribers: dict[str, EventSubscription] = {}
        self._sync_handlers: list[SyncEventHandler] = []
        self._published_count = 0
        self._dropped_count = 0

    @property
    def published_count(self) -> int:
        with self._lock:
            return self._published_count

    @property
    def dropped_count(self) -> int:
        with self._lock:
            return self._dropped_count + sum(
                sub.dropped_count for sub in self._subscribers.values()
            )

    def subscribe(self, capacity: Optional[int] = None) -> EventSubscription:
        sub_id = f"sub-{uuid.uuid4().hex[:8]}"
        sub = EventSubscription(sub_id, capacity or self._default_capacity)
        with self._lock:
            self._subscribers[sub_id] = sub
        return sub

    def unsubscribe(self, subscription: EventSubscription) -> None:
        with self._lock:
            self._subscribers.pop(subscription.subscriber_id, None)

    def add_handler(self, handler: SyncEventHandler) -> None:
        with self._lock:
            self._sync_handlers.append(handler)

    def remove_handler(self, handler: SyncEventHandler) -> None:
        with self._lock:
            self._sync_handlers = [h for h in self._sync_handlers if h != handler]

    def publish(self, event: TelemetryEvent) -> None:
        with self._lock:
            self._published_count += 1
            subs = tuple(self._subscribers.values())
            handlers = tuple(self._sync_handlers)
        for sub in subs:
            sub.offer(event)
        for handler in handlers:
            try:
                handler(event)
            except Exception:
                # Telemetry handler failures must never crash runtime workers.
                pass

    def emit(
        self,
        event_type: str,
        category: EventCategory,
        *,
        severity: EventSeverity = EventSeverity.INFO,
        intent_revision: Optional[int] = None,
        screen_revision: Optional[int] = None,
        request_id: Optional[str] = None,
        payload: Optional[dict[str, object]] = None,
        simulated: Optional[bool] = None,
        event_monotonic_ns: Optional[int] = None,
    ) -> TelemetryEvent:
        event = TelemetryEvent(
            event_id=f"evt-{uuid.uuid4().hex[:12]}",
            event_type=event_type,
            category=category,
            severity=severity,
            monotonic_ns=self._clock_ns() if event_monotonic_ns is None else event_monotonic_ns,
            intent_revision=intent_revision,
            screen_revision=screen_revision,
            request_id=request_id,
            payload={} if payload is None else dict(payload),
            simulated=self._simulated if simulated is None else simulated,
            wall_time_iso=utc_iso_now(),
        )
        self.publish(event)
        return event

    def make_state_transition_handler(self) -> Callable[[StateTransition], None]:
        """Return a StateMachine listener that emits typed STATE telemetry events (SM-03)."""

        def _on_transition(transition: StateTransition) -> None:
            severity = (
                EventSeverity.WARNING
                if transition.to_state.value in ("PAUSED", "STOPPED", "RECOVERING")
                else EventSeverity.INFO
            )
            self.emit(
                event_type="state_transition",
                category=EventCategory.STATE,
                severity=severity,
                intent_revision=transition.intent_revision,
                screen_revision=transition.screen_revision,
                payload=transition.to_dict(),
                event_monotonic_ns=transition.monotonic_ns,
            )

        return _on_transition
